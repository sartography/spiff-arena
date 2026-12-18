import os
import time
from typing import Any

from flask import current_app

from spiffworkflow_backend.data_stores.json import JSONDataStore
from spiffworkflow_backend.data_stores.kkv import KKVDataStore
from spiffworkflow_backend.models.db import db
from spiffworkflow_backend.models.json_data_store import JSONDataStoreModel
from spiffworkflow_backend.models.kkv_data_store import KKVDataStoreModel
from spiffworkflow_backend.models.message_model import MessageModel
from spiffworkflow_backend.models.process_group import ProcessGroup
from spiffworkflow_backend.models.process_model import ProcessModelInfo
from spiffworkflow_backend.models.reference_cache import ReferenceCacheModel
from spiffworkflow_backend.services.file_system_service import FileSystemService
from spiffworkflow_backend.services.message_definition_service import MessageDefinitionService
from spiffworkflow_backend.services.process_model_schedule_service import ProcessModelScheduleService
from spiffworkflow_backend.services.process_model_service import ProcessModelService
from spiffworkflow_backend.services.reference_cache_service import ReferenceCacheService
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from spiffworkflow_backend.services.upsearch_service import UpsearchService


class DataSetupService:
    @classmethod
    def run_setup(cls) -> list:
        return cls.refresh_process_model_caches()

    @classmethod
    def refresh_process_model_caches(cls) -> list:
        """Build a cache of all processes, messages, correlation keys, and start events.

        These all exist within processes located on the file system, so we can quickly reference them
        from the database.
        """
        started_at = time.monotonic()
        # Files changed after this were saved during the refresh, which then leaves their schedules alone.
        files_read_from = time.time()
        process_models_read: list[str] = []
        process_model_count = 0
        failing_process_models = []
        dmn_failures: list[tuple[str, str]] = []
        files = FileSystemService.walk_files_from_root_path(True, None)
        reference_objects: dict[str, ReferenceCacheModel] = {}
        all_data_store_specifications: dict[tuple[str, str, str], Any] = {}
        all_message_models: dict[tuple[str, str], MessageModel] = {}
        references = []

        for file in files:
            if FileSystemService.is_process_model_json_file(file):
                process_model = ProcessModelService.get_process_model_from_path(file)
                process_model_count += 1
                process_models_read.append(process_model.id)
                model_refs, model_failures = cls._extract_process_model_references(
                    process_model, reference_objects, dmn_failures=dmn_failures
                )
                references.extend(model_refs)
                failing_process_models.extend(model_failures)
            elif FileSystemService.is_data_store_json_file(file):
                relative_location = FileSystemService.relative_location(file)
                file_name = os.path.basename(file)
                (identifier, _) = os.path.splitext(file_name)
                reference_cache = ReferenceCacheModel.from_params(
                    identifier,
                    identifier,
                    "data_store",
                    file_name,
                    relative_location,
                    None,
                    False,
                )
                ReferenceCacheService.add_unique_reference_cache_object(reference_objects, reference_cache)
            elif FileSystemService.is_process_group_json_file(file):
                try:
                    process_group = ProcessModelService.find_or_create_process_group(os.path.dirname(file))
                    cls._collect_data_store_specifications(process_group, file, all_data_store_specifications)
                    MessageDefinitionService.collect_message_models(process_group, process_group.id, all_message_models)
                except Exception:
                    current_app.logger.warning(f"Failed to load process group from file @ '{file}'", exc_info=True)
                    continue

        ReferenceCacheService.add_new_generation(reference_objects)
        cls._sync_data_store_models_with_specifications(all_data_store_specifications)

        usage_map = cls._build_message_usage_map(references, all_message_models)
        MessageDefinitionService.delete_all_message_models()
        db.session.commit()
        MessageDefinitionService.save_all_message_models(all_message_models, usage_map)
        db.session.commit()

        # Models with unreadable BPMN keep their schedules until the files parse again.
        unparsed = [failure[0] for failure in failing_process_models]
        cls._update_process_model_caches_for_references(references, failing_process_models)
        cls._sync_process_model_schedules(
            references, unparsed=unparsed, full_refresh_read=process_models_read, files_changed_since=files_read_from
        )
        # Report invalid decisions separately so they do not prevent the registration of BPMN timers.
        failing_process_models.extend(dmn_failures)
        current_app.logger.info(
            f"Refreshed process model caches: {process_model_count} process models, {len(references)} references,"
            f" {len(failing_process_models)} failures, in {time.monotonic() - started_at:.1f}s"
        )
        return failing_process_models

    @classmethod
    def refresh_single_process_model_cache(cls, process_model_id: str) -> list:
        current_app.logger.debug(f"DataSetupService.refresh_single_process_model_cache() start for {process_model_id}")

        failing_process_models = []
        reference_objects: dict[str, ReferenceCacheModel] = {}

        try:
            process_model = ProcessModelService.get_process_model(process_model_id)
            references, model_failures = cls._extract_process_model_references(process_model, reference_objects)
            failing_process_models.extend(model_failures)
            cls._update_process_model_caches_for_references(references, failing_process_models)
            if not model_failures:
                cls._update_message_usage_for_process_model(process_model_id, references)
                cls._sync_process_model_schedules(references, process_model_id=process_model_id)
        except Exception as ex:
            failing_process_models.append((process_model_id, str(ex)))

        current_app.logger.debug(f"DataSetupService.refresh_single_process_model_cache() end for {process_model_id}")
        return failing_process_models

    @classmethod
    def _build_message_usage_map(
        cls, references: list, all_message_models: dict[tuple[str, str], Any]
    ) -> dict[tuple[str, str], list[str]]:
        """Map message definitions to models whose tasks/events reference them."""
        usage: dict[tuple[str, str], set[str]] = {}
        message_locations_by_identifier = cls._message_locations_by_identifier(all_message_models.keys())
        for ref in references:
            for msg_name in ref.referenced_messages:
                nearest_location = cls._find_nearest_message_location(
                    ref.relative_location, message_locations_by_identifier.get(msg_name, set())
                )
                if nearest_location is None:
                    continue
                usage.setdefault((msg_name, nearest_location), set()).add(ref.relative_location)
        return {k: sorted(v) for k, v in usage.items()}

    @classmethod
    def _update_message_usage_for_process_model(cls, process_model_id: str, references: list) -> None:
        """After a single-model refresh, update process_model_identifiers on affected MessageModels."""
        new_message_names = {msg_name for ref in references for msg_name in ref.referenced_messages}
        message_models = (
            MessageModel.query.filter(MessageModel.identifier.in_(new_message_names)).all()  # type: ignore
            if new_message_names
            else []
        )
        message_locations_by_identifier = cls._message_locations_by_identifier(
            (message_model.identifier, message_model.location) for message_model in message_models
        )
        message_models_by_key = {
            (message_model.identifier, message_model.location): message_model for message_model in message_models
        }

        # Remove this process model from all messages it's no longer in
        MessageDefinitionService.remove_process_model_from_usage(process_model_id)

        # Add it to messages its tasks/events now reference
        for ref in references:
            for msg_name in ref.referenced_messages:
                nearest_location = cls._find_nearest_message_location(
                    ref.relative_location, message_locations_by_identifier.get(msg_name, set())
                )
                if nearest_location is None:
                    continue

                message = message_models_by_key.get((msg_name, nearest_location))
                if message is None:
                    continue

                ids = list(message.process_model_identifiers or [])
                if process_model_id in ids:
                    continue

                ids.append(process_model_id)
                message.process_model_identifiers = sorted(ids)
                db.session.add(message)
        db.session.commit()

    @classmethod
    def refresh_message_usage_for_process_groups(cls, process_group_ids: set[str], message_identifiers: set[str]) -> None:
        """Refresh affected usage inside the caller's transaction, without rebuilding other caches."""
        if not message_identifiers:
            return
        message_models = MessageModel.query.filter(MessageModel.identifier.in_(message_identifiers)).all()  # type: ignore
        models_by_key = {(model.identifier, model.location): model for model in message_models}
        references = []
        refreshed_model_ids: set[str] = set()
        # Avoid parsing a subtree twice when both its parent and child groups changed.
        roots = {
            group_id
            for group_id in process_group_ids
            if not any(group_id.startswith(f"{other}/") for other in process_group_ids if other != group_id)
        }
        for group_id in roots:
            model_files = FileSystemService.walk_files(
                os.path.join(FileSystemService.root_path(), group_id.replace("/", os.sep)),
                FileSystemService.standard_directory_predicate(recursive=True),
                FileSystemService.is_process_model_json_file,
            )
            for model_file in model_files:
                try:
                    process_model = ProcessModelService.get_process_model_from_path(model_file)
                    model_references = SpecFileService.get_references_for_process(process_model)
                except Exception:
                    # Unreadable metadata or invalid BPMN must not prevent saving a shared definition.
                    # Preserve this model's known usage and continue with the remaining models.
                    current_app.logger.warning("Could not refresh message usage for %s", model_file, exc_info=True)
                    continue
                references.extend(model_references)
                refreshed_model_ids.add(process_model.id)
        usage_map = cls._build_message_usage_map(references, models_by_key)
        for key, model in models_by_key.items():
            previous_ids = set(model.process_model_identifiers or []) - refreshed_model_ids
            model.process_model_identifiers = sorted(previous_ids | set(usage_map.get(key, [])))
            db.session.add(model)

    @classmethod
    def _message_locations_by_identifier(cls, message_model_keys: Any) -> dict[str, set[str]]:
        locations_by_identifier: dict[str, set[str]] = {}
        for identifier, location in message_model_keys:
            locations_by_identifier.setdefault(identifier, set()).add(location)
        return locations_by_identifier

    @classmethod
    def _find_nearest_message_location(cls, process_model_id: str, candidate_locations: set[str]) -> str | None:
        for location in UpsearchService.upsearch_locations(process_model_id):
            if location in candidate_locations:
                return location
        return None

    @classmethod
    def _collect_data_store_specifications(
        cls, process_group: ProcessGroup, file_name: str, all_data_store_specifications: dict[tuple[str, str, str], Any]
    ) -> None:
        for data_store_type, specs_by_id in process_group.data_store_specifications.items():
            if not isinstance(specs_by_id, dict):
                current_app.logger.warning(f"Expected dictionary as value for key '{data_store_type}' in file @ '{file_name}'")
                continue

            for identifier, specification in specs_by_id.items():
                location = specification.get("location")
                if location is None:
                    current_app.logger.warning(
                        f"Location missing from data store specification '{identifier}' in file @ '{file_name}'"
                    )
                    continue

                all_data_store_specifications[(data_store_type, location, identifier)] = specification

    @classmethod
    def _sync_data_store_models_with_specifications(cls, all_data_store_specifications: dict[tuple[str, str, str], Any]) -> None:
        all_data_store_models: dict[tuple[str, str, str], Any] = {}

        kkv_models = db.session.query(KKVDataStoreModel).all()
        json_models = db.session.query(JSONDataStoreModel).all()

        for kkv_model in kkv_models:
            all_data_store_models[("kkv", kkv_model.location, kkv_model.identifier)] = kkv_model

        for json_model in json_models:
            all_data_store_models[("json", json_model.location, json_model.identifier)] = json_model

        specification_keys = set(all_data_store_specifications.keys())
        model_keys = set(all_data_store_models.keys())

        #
        # At this point we have a dictionary of all data store specifications from all the process_group.json files and
        # a dictionary of all data store models. These two dictionaries use the same key format of (type, location, identifier)
        # which allows checking to see if a given data store has a specification and/or a model.
        #
        # With this we can perform set operations on the keys of the two dictionaries to figure out what needs to be
        # inserted, updated or deleted. If a key has a specification but not a model, an insert needs to happen. If a key
        # has a specification and a model, an update needs to happen. If a key has a model but no specification, a delete
        # needs to happen.
        #

        keys_to_insert = specification_keys - model_keys
        keys_to_update = specification_keys & model_keys
        keys_to_delete = model_keys - specification_keys

        current_app.logger.debug(f"DataSetupService: all_data_store_specifications: {all_data_store_specifications}")
        current_app.logger.debug(f"DataSetupService: all_data_store_models: {all_data_store_models}")
        current_app.logger.debug(f"DataSetupService: keys_to_insert: {keys_to_insert}")
        current_app.logger.debug(f"DataSetupService: keys_to_update: {keys_to_update}")
        current_app.logger.debug(f"DataSetupService: keys_to_delete: {keys_to_delete}")

        model_creators = {
            "kkv": KKVDataStore.create_instance,
            "json": JSONDataStore.create_instance,
        }

        def update_model_from_specification(model: Any, key: tuple[str, str, str]) -> None:
            specification = all_data_store_specifications.get(key)
            if specification is None:
                current_app.logger.debug(
                    f"DataSetupService: was expecting key '{key}' to point to a data store specification for model updating."
                )
                return

            name = specification.get("name")
            schema = specification.get("schema")

            if name is None or schema is None:
                current_app.logger.warning(
                    f"DataSetupService: was expecting key '{key}' to point to a valid data store specification for model"
                    " updating."
                )
                return

            model.name = name
            model.schema = schema
            model.description = specification.get("description")

        for key in keys_to_insert:
            data_store_type, location, identifier = key

            if data_store_type not in model_creators:
                current_app.logger.warning(f"DataSetupService: cannot create model for type '{data_store_type}'.")
                continue

            model = model_creators[data_store_type](identifier, location)
            update_model_from_specification(model, key)
            db.session.add(model)

        for key in keys_to_update:
            model = all_data_store_models.get(key)
            if model is None:
                current_app.logger.debug(
                    f"DataSetupService: was expecting key '{key}' to point to a data store model for model updating."
                )
                continue
            update_model_from_specification(model, key)

        for key in keys_to_delete:
            model = all_data_store_models.get(key)
            if model is None:
                current_app.logger.debug(f"DataSetupService: was expecting key '{key}' to point to a data store model to delete.")
                continue
            db.session.delete(model)

    @classmethod
    def _extract_process_model_references(
        cls,
        process_model: ProcessModelInfo,
        reference_objects: dict[str, ReferenceCacheModel],
        *,
        dmn_failures: list[tuple[str, str]] | None = None,
    ) -> tuple[list, list]:
        failing_process_models = []
        references = []

        current_app.logger.debug(f"Extracting References for Process Model: {process_model.display_name}")

        try:
            refs = SpecFileService.get_references_for_process(process_model, dmn_failures=dmn_failures)
            for ref in refs:
                try:
                    reference_cache = ReferenceCacheModel.from_spec_reference(ref)
                    ReferenceCacheService.add_unique_reference_cache_object(reference_objects, reference_cache)
                    db.session.commit()
                    references.append(ref)
                except Exception as ex:
                    failing_process_models.append(
                        (
                            f"{ref.relative_location}/{ref.file_name}",
                            repr(ex),
                        )
                    )
        except Exception as ex2:
            failing_process_models.append(
                (
                    f"{process_model.id}",
                    str(ex2),
                )
            )

        return references, failing_process_models

    @classmethod
    def _sync_process_model_schedules(
        cls,
        references: list,
        *,
        unparsed: list[str] | None = None,
        full_refresh_read: list[str] | None = None,
        files_changed_since: float | None = None,
        process_model_id: str | None = None,
    ) -> None:
        """Bring the schedules in step with the references: all models (a full refresh), or one (process_model_id).

        A timer that cannot be scheduled is logged, so a save or git pull does not fail on it. A database error is
        raised for one model, so the save reports it; a full refresh logs it and goes on.
        """
        try:
            expressions, schedule_failures = ProcessModelScheduleService.cycle_expressions_by_process_model(references)
            if process_model_id is not None:
                # A model whose files no longer have a cycle timer, or no primary process, loses its schedule.
                expressions.setdefault(process_model_id, None)
            schedule_failures.extend(
                ProcessModelScheduleService.sync_process_model_schedules(
                    expressions,
                    full_refresh_read=full_refresh_read,
                    unparsed=unparsed or [],
                    files_changed_since=files_changed_since,
                )
            )
        except Exception:
            db.session.rollback()
            if process_model_id is not None:
                raise
            current_app.logger.exception("Failed to update the process model schedules")
            return
        for location, error in schedule_failures:
            current_app.logger.warning(f"Process model schedule for {location}: {error}")

    @classmethod
    def _update_process_model_caches_for_references(cls, references: list, failing_process_models: list) -> None:
        for ref in references:
            try:
                SpecFileService.update_caches_except_process(ref)
                db.session.commit()
            except Exception as ex:
                failing_process_models.append(
                    (
                        f"{ref.relative_location}/{ref.file_name}",
                        repr(ex),
                    )
                )
