from flask import g

from spiffworkflow_backend.exceptions.api_error import ApiError
from spiffworkflow_backend.services.data_setup_service import DataSetupService
from spiffworkflow_backend.services.git_service import GitService
from spiffworkflow_backend.services.process_model_import_service import ModelAliasNotFoundError
from spiffworkflow_backend.services.process_model_import_service import ProcessModelImportService


def process_model_import(modified_process_group_id: str, body: dict) -> tuple[dict, int]:
    repository_url = body.get("repository_url")
    if not repository_url:
        raise ApiError("missing_repository_url", "Repository URL or model alias is required", status_code=400)

    unmodified_process_group_id = modified_process_group_id.replace(":", "/")

    # Determine if it's a GitHub URL or a model alias
    import_source_type = "github"
    if ProcessModelImportService.is_valid_github_url(repository_url):
        process_model = ProcessModelImportService.import_from_github_url(
            url=repository_url, process_group_id=unmodified_process_group_id
        )
    elif ProcessModelImportService.is_model_alias(repository_url):
        try:
            process_model = ProcessModelImportService.import_from_model_alias(
                alias=repository_url, process_group_id=unmodified_process_group_id
            )
            import_source_type = "marketplace"
        except ModelAliasNotFoundError as ex:
            raise ApiError("model_alias_not_found", str(ex), status_code=404) from ex
    else:
        raise ApiError("invalid_import_source", "The provided value is not a valid GitHub URL or model alias", status_code=400)

    commit_message = (
        f"User: {g.user.username} imported process model from {import_source_type} "
        f"({repository_url}) into {unmodified_process_group_id}"
    )
    GitService.commit_on_save(commit_message)

    # As for a copy: the new model's caches, including its schedule if its primary process has a cycle timer.
    refresh_failures = DataSetupService.refresh_single_process_model_cache(process_model.id)
    if refresh_failures:
        # The model is imported and committed, but nothing would schedule it until its next save or a full refresh.
        details = "; ".join(f"{location}: {error}" for location, error in refresh_failures)
        raise ApiError(
            error_code="process_model_cache_refresh_failed",
            message=f"Imported {process_model.id} but could not refresh its cache: {details}",
            status_code=500,
        )

    return {"process_model": process_model.to_dict(), "import_source": repository_url}, 201
