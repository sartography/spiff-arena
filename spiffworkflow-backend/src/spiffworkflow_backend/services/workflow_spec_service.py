import os
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import NewType

from flask import current_app
from lxml import etree  # type: ignore
from lxml.etree import XMLSyntaxError  # type: ignore
from SpiffWorkflow.bpmn.parser.ValidationException import ValidationException  # type: ignore
from SpiffWorkflow.bpmn.specs.bpmn_process_spec import BpmnProcessSpec  # type: ignore

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.models.file import File
from spiffworkflow_backend.models.file import FileType
from spiffworkflow_backend.models.process_model import ProcessModelInfo
from spiffworkflow_backend.models.reference_cache import ReferenceCacheModel
from spiffworkflow_backend.services.custom_parser import MyCustomParser
from spiffworkflow_backend.services.file_system_service import FileSystemService
from spiffworkflow_backend.services.process_model_service import ProcessModelService
from spiffworkflow_backend.services.spec_file_service import SpecFileService

IdToBpmnProcessSpecMapping = NewType("IdToBpmnProcessSpecMapping", dict[str, BpmnProcessSpec])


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
        parser.load_dmn_approvals(process_model_identifier)
        try:
            for filename, file_type, data in files:
                try:
                    if file_type == FileType.bpmn.value:
                        bpmn: etree.Element = ProcessModelService.get_etree_from_xml_bytes(data)
                        parser.add_bpmn_xml(bpmn, filename=filename)
                    elif file_type == FileType.dmn.value:
                        if parser.dmn_approvals is None:
                            parser.add_dmn_xml(ProcessModelService.get_etree_from_xml_bytes(data), filename=filename)
                        else:
                            # Keep the exact text: approvals compare it, and the saved definition stores it.
                            # Provider starts pass paths under the provider root. Name the started model's files by
                            # basename, as repository starts do, so one approval fits both.
                            path = PurePosixPath(filename)
                            name = path.name if path.parent.as_posix() == process_model_identifier else filename
                            parser.add_dmn_str(data, filename=name, import_namespaces=parser.dmn_approvals.import_namespaces)
                except XMLSyntaxError as exception:
                    raise ApiError.from_invalid_xml(filename, exception) from exception
            if process_id is None or process_id == "":
                raise ApiError(
                    error_code="no_primary_bpmn_error",
                    message=f"There is no primary BPMN process id defined for process_model {process_model_identifier}",
                )
            if resolve_repository_dependencies:
                cls.update_spiff_parser_with_all_process_dependency_files(parser)
            return cls.compile_specs(parser, process_id)
        except ValidationException as ve:
            raise ApiError(
                error_code="process_instance_validation_error",
                message="Failed to parse the Workflow Specification. " + f"Error is '{str(ve)}.'",
                file_name=ve.file_name,
                task_name=ve.name,
                task_id=ve.id,
                tag=ve.tag,
            ) from ve

    @staticmethod
    def compile_specs(parser: MyCustomParser, process_id: str) -> tuple[BpmnProcessSpec, IdToBpmnProcessSpecMapping]:
        bpmn_process_spec = parser.get_spec(process_id)

        # returns a dict of {process_id: bpmn_process_spec}, otherwise known as an IdToBpmnProcessSpecMapping
        subprocesses = parser.get_subprocess_specs(process_id)
        if parser.dmn_approvals is not None:
            try:
                parser.dmn_approvals.check_start([bpmn_process_spec, *subprocesses.values()])  # type: ignore[no-untyped-call]
            except ValueError as exception:
                raise ApiError(error_code="process_instance_validation_error", message=str(exception)) from exception
        return (bpmn_process_spec, subprocesses)

    @classmethod
    def update_spiff_parser_with_all_process_dependency_files(
        cls,
        parser: MyCustomParser,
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
            parser.add_sibling_dmn_files(new_bpmn_file_full_path)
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
        process_models = ProcessModelService.get_process_models(recursive=True)
        for process_model in process_models:
            try:
                refs = SpecFileService.reference_map(SpecFileService.get_references_for_process(process_model))
                bpmn_process_identifiers = refs.keys()
                if bpmn_process_identifier in bpmn_process_identifiers:
                    SpecFileService.update_process_cache(refs[bpmn_process_identifier])
                    return FileSystemService.full_path_to_process_model_file(process_model)
            except Exception:
                current_app.logger.warning("Failed to parse process ", process_model.id)
        return None
