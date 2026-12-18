from unittest.mock import patch

import pytest
from flask import Flask

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.services.process_instance_runtime import ProcessInstanceRuntime
from spiffworkflow_backend.services.process_model_import_service import ProcessModelImportService
from spiffworkflow_backend.services.spec_file_service import ProcessModelFileInvalidError
from spiffworkflow_backend.services.spec_file_service import SpecFileService
from tests.spiffworkflow_backend.helpers.base_test import BaseTest
from tests.spiffworkflow_backend.helpers.test_data import load_test_spec
from tests.spiffworkflow_backend.unit.test_feel_dmn import policy_dmn

EDITOR_ATTRIBUTE = policy_dmn().replace("<definitions ", '<definitions editorAttribute="old" ')
# The decision reads another decision in the same file through a file-qualified reference.
SAME_FILE_REFERENCE = policy_dmn(
    extra='<decision id="base" name="Base"><literalExpression><text>1</text></literalExpression></decision>'
).replace(
    '<decision id="score" name="Score">',
    '<decision id="score" name="Score"><informationRequirement id="needs_base">'
    '<requiredDecision href="policy.dmn#base"/></informationRequirement>',
)


@pytest.mark.parametrize(
    "xml",
    [
        EDITOR_ATTRIBUTE,
        policy_dmn().replace("<definitions ", "<!DOCTYPE definitions><definitions "),
        policy_dmn().replace("<definitions ", '<?xml-stylesheet href="external.xsl"?><definitions '),
        policy_dmn(extra='<include xmlns="http://www.w3.org/2001/XInclude" href="another.xml"/>'),
        policy_dmn(
            extra='<import namespace="urn:other" importType="https://www.omg.org/spec/DMN/20191111/MODEL/" name="other"/>'
        ),
        policy_dmn().replace("20191111/MODEL/", "20200101/MODEL/"),
        policy_dmn().replace("</definitions>", ""),
    ],
    ids=["schema", "dtd", "stylesheet", "xinclude", "dmn-import", "unknown-version", "malformed"],
)
def test_validation_rejects_a_dmn_file(xml: str) -> None:
    with pytest.raises(ProcessModelFileInvalidError, match="dmn xml"):
        SpecFileService.validate_dmn_xml("policy.dmn", xml.encode())


def test_package_with_an_invalid_decision_writes_nothing() -> None:
    package = {"files": [{"path": "valid.dmn", "content": policy_dmn()}, {"path": "bad.dmn", "content": EDITOR_ATTRIBUTE}]}
    with patch.object(ProcessModelImportService, "_ensure_process_group") as create_group:
        with pytest.raises(ApiError, match="dmn xml") as rejected:
            ProcessModelImportService.import_from_filestore_package(package, "finance")
        create_group.assert_not_called()
    assert rejected.value.file_name == "bad.dmn"


def test_package_check_uses_the_installed_file_name() -> None:
    ProcessModelImportService._validate_decisions({"review/policy.dmn": SAME_FILE_REFERENCE.encode()})


class TestDmnFileValidation(BaseTest):
    def test_rejected_save_keeps_the_stored_file(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        prior = SpecFileService.get_data(model, "policy.dmn")
        with pytest.raises(ProcessModelFileInvalidError, match="line"):
            SpecFileService.update_file(model, "policy.dmn", EDITOR_ATTRIBUTE.encode())
        assert SpecFileService.get_data(model, "policy.dmn") == prior

    def test_stored_file_is_not_checked_again(self, app: Flask, with_db_and_bpmn_file_cleanup: None) -> None:
        # Files saved before this check, or synced through git, keep their references and keep running.
        model = load_test_spec("test_group/feel_dmn", process_model_source_directory="feel_dmn")
        SpecFileService.write_file_data_to_system(SpecFileService.full_file_path(model, "policy.dmn"), EDITOR_ATTRIBUTE.encode())
        assert "score" in [ref.identifier for ref in SpecFileService.get_references_for_process(model)]
        runtime = ProcessInstanceRuntime(self.create_process_instance_from_process_model(model))
        runtime.do_engine_steps(save=True)
        self.complete_next_manual_task(runtime)
        assert runtime.get_data()["score"] == 2
