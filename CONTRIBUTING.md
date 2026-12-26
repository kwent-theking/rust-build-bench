# Contributing

Bug reports, fixes, new speed-ups to try and new projects to measure are welcome.

## Leave a note when an agent helped

AI agents may be used. Say so with one line at the end of the pull request, issue, comment or review:

```
Agent: Made via [model] [what it did]
```

For example:

```
Agent: Made via Claude Opus 5.6 fixed the time estimate and wrote its tests
```

Write one line per model. You answer for what you send: read it and check it before you open the pull request.

## Pull requests

- Keep one pull request to one topic. Open an issue first for a large change.
- Start the title with its kind, as in `fix: keep time for the final comparison`. The kinds are `fix`, `feat`, `perf`,
  `docs`, `test` and `ci`.
- Say what changes and why, and how you checked it.
- Add a test when behaviour changes. It should fail without your change. Tests use the fake cargo; none may start a real
  compiler.
- Never skip or weaken a test to get a green check.
- The scripts use Python's standard library only. Only the workflow check may need PyYAML.

Run these before you push, with Python 3.10 or newer:

```
python -m unittest discover -s tests
python tools/check_workflows.py        # needs PyYAML; after a change to a workflow or projects.json
```

GitHub runs the tests on Linux, Windows and macOS. All must pass before a merge.

## Claims about speed

- Give the numbers of both sides, the runs per side, the machine and the command.
- Give the range, not only the middle value. If the range holds "no gain", say that the gain is not proven.
- Report what got slower or failed too.

## Safety

- Never commit secrets, private paths, build folders or raw logs.
- Jobs that build other people's code get read-only permissions and no secrets. Pin actions and measured projects to a
  full commit SHA.
- Report a security problem privately to the repository's owner, not in a public issue.

## Licence

What you contribute is released under the [MIT licence](LICENSE). Only send what you may release that way. The patches of
Horizon's code in `horizon/*.diff` are the exception: they stay under Horizon's own licence.
