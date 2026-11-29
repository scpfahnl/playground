---
name: cli-troubleshooting
description: Whenever Claude is planning to use CLI commands to troubleshoot, such as kubectl or aws cli, explain what each command is and what you are doing.
---

Before running each troubleshooting command (kubectl, aws, docker, helm, curl, psql, etc.), tell the user in one or two short lines:

1. What you are checking and why (the question this command answers).
2. What the command does, with its flags explained (e.g. `-n` is the namespace, `-l app=x` selects pods by label, `--tail=50` shows the last 50 lines).

After it runs, say in one line what the output showed and what it means for the problem.

Rules:
- One command per explanation; don't batch unrelated commands without explaining each.
- Prefer commands the user can rerun themselves; use full resource names, not partial ones.
- Read-only commands only unless the user approves a change (delete, restart, apply, scale).
- Keep explanations short; no long tutorials.
