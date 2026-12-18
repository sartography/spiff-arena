import os
from collections.abc import Iterable
from typing import NewType

from flask import current_app
from lxml import etree  # type: ignore
from lxml.etree import XMLSyntaxError  # type: ignore
from SpiffWorkflow.bpmn.parser.ValidationException import ValidationException  # type: ignore
from SpiffWorkflow.bpmn.specs.bpmn_process_spec import BpmnProcessSpec  # type: ignore
from SpiffWorkflow.spiff.parser.process import SpiffBpmnParser  # type: ignore

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.models.file import File
from spiffworkflow_backend.models.file import FileType
from spiffworkflow_backend.models.process_model import ProcessModelInfo
from spiffworkflow_backend.models.reference_cache import ReferenceCacheModel
from spiffworkflow_backend.services.custom_parser import MyCustomParser
from spiffworkflow_backend.services.dmn import DecisionValidationError
from spiffworkflow_backend.services.file_system_service import FileSystemService
from spiffworkflow_backend.services.process_model_service import ProcessModelService
from spiffworkflow_backend.services.spec_file_service import SpecFileService

IdToBpmnProcessSpecMapping = NewType("IdToBpmnProcessSpecMapping", dict[str, BpmnProcessSpec])


class InvalidDecisionModelError(ApiError):
    """A DMN definition failed validation before a process instance could start."""


class WorkflowSpecService:
    @classmethod
    def get_spec(
        cls,
        files: list[File],
        process_model_info: ProcessModelInfo,
        process_id_to_run: str | None = None,
    ) -> tuple[BpmnProcessSpec, IdToBpmnProcessSpecMapping]:
        """Load repository files and resolve their called-process dependencies."""
        return cls.get_spec_from_files(
            ((file.name, file.type, SpecFileService.get_data(process_model_info, file.name)) for file in files),
            process_model_info.id,
            process_id_to_run or process_model_info.primary_process_id,
            resolve_repository_dependencies=True,
        )

    @classmethod
    def get_spec_from_files(
        cls,
        files: Iterable[tuple[str, str, bytes]],
        process_model_identifier: str,
        process_id: str | None,
        *,
        resolve_repository_dependencies: bool = False,
    ) -> tuple[BpmnProcessSpec, IdToBpmnProcessSpecMapping]:
        """Compile (filename, file type, contents) inputs with shared validation.

        By default the supplied files are authoritative. Repository callers may
        explicitly enable discovery of additional called-process dependencies.
        """
        parser = MyCustomParser()
        try:
            for filename, file_type, data in files:
                try:
                    if file_type == FileType.bpmn.value:
                        bpmn: etree.Element = ProcessModelService.get_etree_from_xml_bytes(data)
                        parser.add_bpmn_xml(bpmn, filename=filename)
                    elif file_type == FileType.dmn.value:
                        parser.add_dmn_str(data, filename=filename)
                except XMLSyntaxError as exception:
                    raise ApiError.from_invalid_xml(filename, exception) from exception
            if process_id is None or process_id == "":
                raise ApiError(
                    error_code="no_primary_bpmn_error",
                    message=f"There is no primary BPMN process id defined for process_model {process_model_identifier}",
                )
            if resolve_repository_dependencies:
                cls.update_spiff_parser_with_all_process_dependency_files(parser)

            bpmn_process_spec = parser.get_spec(process_id)

            # returns a dict of {process_id: bpmn_process_spec}, otherwise known as an IdToBpmnProcessSpecMapping
            subprocesses = parser.get_subprocess_specs(process_id)
        except DecisionValidationError as exc:
            raise InvalidDecisionModelError("process_instance_validation_error", exc.args[0], file_name=exc.file_name) from None
        except ValidationException as ve:
            raise ApiError(
                error_code="process_instance_validation_error",
                message="Failed to parse the Workflow Specification. " + f"Error is '{str(ve)}.'",
                file_name=ve.file_name,
                task_name=ve.name,
                task_id=ve.id,
                tag=ve.tag,
            ) from ve
        return (bpmn_process_spec, subprocesses)

    @classmethod
    def update_spiff_parser_with_all_process_dependency_files(
        cls,
        parser: SpiffBpmnParser,
        processed_identifiers: set[str] | None = None,
    ) -> None:
        if processed_identifiers is None:
            processed_identifiers = set()
        runtime_dependencies = parser.get_process_dependencies()

        # since get_process_dependencies() returns a set with None sometimes, we need to remove it
        runtime_dependencies = runtime_dependencies - {None}

        runtime_dependencies_new = runtime_dependencies - processed_identifiers
        bpmn_process_identifiers_in_parser = parser.get_process_ids()

        new_bpmn_files = set()
        for bpmn_process_identifier in runtime_dependencies_new:
            # ignore identifiers that spiff already knows about
            if bpmn_process_identifier in bpmn_process_identifiers_in_parser:
                continue

            new_bpmn_file_full_path = cls.bpmn_file_full_path_from_bpmn_process_identifier(bpmn_process_identifier)
            new_bpmn_files.add(new_bpmn_file_full_path)
            dmn_file_glob = os.path.join(os.path.dirname(new_bpmn_file_full_path), "*.dmn")
            parser.add_dmn_files_by_glob(dmn_file_glob)
            processed_identifiers.add(bpmn_process_identifier)

        if new_bpmn_files:
            parser.add_bpmn_files(new_bpmn_files)
            cls.update_spiff_parser_with_all_process_dependency_files(parser, processed_identifiers)

    @classmethod
    def bpmn_file_full_path_from_bpmn_process_identifier(
        cls,
        bpmn_process_identifier: str,
    ) -> str:
        if bpmn_process_identifier is None:
            raise ValueError("bpmn_file_full_path_from_bpmn_process_identifier: bpmn_process_identifier is unexpectedly None")

        spec_reference = ReferenceCacheModel.basic_query().filter_by(identifier=bpmn_process_identifier, type="process").first()
        bpmn_file_full_path = None
        if spec_reference is None:
            bpmn_file_full_path = cls.backfill_missing_spec_reference_records(bpmn_process_identifier)
        else:
            bpmn_file_full_path = os.path.join(
                FileSystemService.root_path(),
                spec_reference.relative_path(),
            )
        if bpmn_file_full_path is None:
            raise ApiError(
                error_code="could_not_find_bpmn_process_identifier",
                message=f"Could not find the the given bpmn process identifier from any sources: {bpmn_process_identifier}",
            )
        return os.path.abspath(bpmn_file_full_path)

    @staticmethod
    def backfill_missing_spec_reference_records(
        bpmn_process_identifier: str,
    ) -> str | None:
        # Discover the BPMN source first. The dependency loader validates its DMN
        # files and must be able to report an invalid decision to the scheduler.
        for process_model in ProcessModelService.get_process_models(recursive=True):
            try:
                files = FileSystemService.get_files(process_model)
            except (ApiError, OSError):
                current_app.logger.warning("Cannot list files for model %s", process_model.id)
                continue
            for file in files:
                if file.type != FileType.bpmn.value:
                    continue
                try:
                    references = SpecFileService.get_references_for_file(file, process_model)
                except (ValidationException, XMLSyntaxError, ApiError, OSError, ValueError):
                    current_app.logger.warning("Cannot parse BPMN file %s in model %s", file.name, process_model.id)
                    continue
                for ref in references:
                    if ref.type == "process" and ref.identifier == bpmn_process_identifier:
                        SpecFileService.update_process_cache(ref)
                        return FileSystemService.full_file_path(process_model, ref.file_name)
        return None
