import re
from typing import Any
from urllib.parse import unquote

from flask import current_app

from spiffworkflow_backend.helpers.public_api_urls import build_public_api_v1_url
from spiffworkflow_backend.models.process_model import ProcessModelInfo
from spiffworkflow_backend.models.script_attributes_context import ScriptAttributesContext
from spiffworkflow_backend.scripts.script import Script
from spiffworkflow_backend.services.process_instance_external_id_service import ProcessInstanceExternalIdService


class MarkdownFileDownloadLink(Script):
    @staticmethod
    def requires_privileged_permissions() -> bool:
        """We have deemed this function safe to run without elevated permissions."""
        return False

    def get_description(self) -> str:
        return """Returns a string which is a string in markdown format."""

    def run(
        self,
        script_attributes_context: ScriptAttributesContext,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        # example input:
        #  "data:some/mimetype;name=testing.txt;base64,spifffiledatadigest+7a2051ffefd1eaf475dbef9fda019cb3d4a10eb8aea4c2c2a84a50a797a541bf"  # noqa: E501
        digest_reference = args[0]
        metadata, payload = digest_reference.rsplit(";base64,", 1)
        match = re.fullmatch(r"spifffiledatadigest\+([0-9a-f]{64})", payload)
        if match is None:
            raise ValueError("Invalid file digest reference")
        digest = match.group(1)
        # Split at the delimiters, not every semicolon/equal sign: older
        # references stored literal filenames while newer ones URI-encode them.
        filename = unquote(metadata.split(";name=", 1)[1])
        label = re.sub(r"([\\\\`*\[\]_<>&])", r"\\\1", filename)
        process_model_identifier = script_attributes_context.process_model_identifier
        if process_model_identifier is None:
            raise self.get_proces_model_identifier_is_missing_error("markdown_file_download_link")
        modified_process_model_identifier = ProcessModelInfo.modify_process_identifier_for_path_param(process_model_identifier)
        process_instance_id = script_attributes_context.process_instance_id
        if process_instance_id is None:
            raise self.get_proces_instance_id_is_missing_error("markdown_file_download_link")
        backend_url = current_app.config["SPIFFWORKFLOW_BACKEND_URL"]
        external_process_instance_id = (
            script_attributes_context.external_process_instance_id
            or ProcessInstanceExternalIdService.external_id_for_url(process_instance_id)
        )
        endpoint = f"process-data-file-download/{modified_process_model_identifier}/{external_process_instance_id}/{digest}"

        url = build_public_api_v1_url(backend_url, endpoint)
        link = f"[{label}]({url})"

        return link


# Backwards compatibility class - same functionality with "Get" prefix
class GetMarkdownFileDownloadLink(MarkdownFileDownloadLink):
    pass
