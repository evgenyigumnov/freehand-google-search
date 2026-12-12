---
name: tmux-subagent
description: Launch a Freehand subagent in tmux, pass it a prompt, and receive its result in the main session.
---

# Freehand tmux subagent

Use this skill from the main Freehand tmux session. From the project root, call the `agent.sh` beside this file. Pass the slug and complete task prompt as arguments; quote the prompt as one shell argument. Do not write it to a prompt file:

```bash
bash <path-to-this-skill>/agent.sh start <slug> "Task prompt goes here"
```

`start` adds a completion instruction to the prompt, including a ready-to-run command in this form:

```bash
bash <path-to-this-skill>/agent.sh report <slug> <main-pane> "short result"
```

The worker runs that command when its task is complete. Use a unique slug for each worker. `start` launches Freehand in the project directory and confirms a folder-trust prompt only when its path matches that directory.

When the command prints `SUBAGENT-STARTED <slug>`, tell the user: **"Subagent started: <slug>. I am now waiting for its completion message."** Then end the turn. Do not poll the worker's pane.

The worker reports by calling `agent.sh report`; the script sends `SUBAGENT-DONE <slug>: <result>` to the main session and closes that worker's `subagent-<slug>` tmux session. When that message arrives in a later turn, review the result and decide whether to start another worker.
