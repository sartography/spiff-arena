# Hide Numeric Process Instance IDs

By default, the API and the frontend identify a process instance by its number, for example `/process-instances/misc:hello/42`.
The numbers increase by one, so anyone who sees one ID can guess others.

You can make the API use a random ID (a UUID) for each process instance instead:

```bash
SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS=true
```

The ID is not a permission. Users still need permission to see a process instance.

## What changes

When the setting is on:

- URLs and API parameters that take a process instance ID take the UUID. The number does not work, and the API returns 404 for it.
- API responses give the UUID where they gave the number, for example `id` on process instances and `process_instance_id` on tasks, logs, and messages.
- Links that the system makes, such as links to tasks and connector callback URLs, use the UUID.

The number stays in the database and in background processing.
Some places can still show it, such as the debug endpoints, connector request payloads (`spiff__process_instance_id`), logs, and data that a process model stores itself.

## Turn it on

1. Deploy a version of the backend and frontend that supports the setting. Keep the setting off.
2. Give the existing process instances a UUID. Process instances that are older than the UUID column do not have one.
   You can do this while the system runs, and you can stop the script and run it again:

   ```bash
   cd spiffworkflow-backend
   uv run python bin/backfill_process_instance_guids.py
   ```

   The script tells you how many rows still have no UUID. Continue when that is 0.
3. Find permission rules that name one process instance by its number, for example a `deny` on `/process-instances/misc:hello/42`.
   Permissions are checked against the URL, so these rules stop matching. Add the same rules with the UUID. Keep the old rules if you think that you will turn the setting off again.
4. Set `SPIFFWORKFLOW_BACKEND_HIDE_NUMERIC_PROCESS_INSTANCE_IDS=true` on all backend servers and background workers at the same time, then restart them.

If a process instance has no UUID when the setting is on, the API shows no ID for it and logs a warning. Run the script again.
When the system needs a link for such a process instance, for example for a task or a connector callback, the task fails with an error that says to run the script.

## Effects on users and integrations

- Bookmarks and links that contain a number stop working, for example links in emails that the system sent before the change.
- API clients that send or store numbers must use the UUID.
- A connector service task that waits for a callback got its callback URL when it started. If that URL contains a number, the callback fails after the change, and the process instance stays in the waiting state. Before you change the setting, find the process instances that wait for a connector callback and let them finish.
- Background workers make links too. If a worker has a different setting than the API servers, it makes links that do not work. Change the setting on all of them together.

If you turn the setting off again, the numbers work again, and links that contain a UUID stop working. The same items apply in the other direction.
