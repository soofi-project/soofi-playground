# Working rules

**Shell state does not persist.** Each `bash` call runs in a new shell that
starts in the session directory, whatever the tool description says about a
persistent session. A `cd` or `export` is lost by the next call. To run a
command in another directory, pass that directory as the `workdir` parameter;
otherwise use absolute paths.

**Finishing.** When the task is done, reply with plain text only and make no
tool call in that same message. Do not announce completion by running `echo`,
and do not emit a JSON block with fields like `analysis`, `plan`, `commands`
or `task_complete` — the text itself is the completion signal. Any further
tool call tells the system you are not finished yet.
