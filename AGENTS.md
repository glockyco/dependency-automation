# Repository Rules

## Scope

This repository is the privileged control plane for Nix dependency pull
requests. It stores automation policy, not application code.

## Security invariants

- Keep `DEPENDENCY_UPDATER_PRIVATE_KEY` only in this repository's Actions secrets.
- Mint one repository-scoped installation token per matrix job.
- Request only contents and pull-request write permissions.
- Represent update commands as argument arrays. Never execute registry values
  through a shell.
- Fail when an update changes a path outside its registry allowlist.
- Keep pull requests review-only. Never merge from an updater workflow.
- Pin every third-party Action to a complete commit SHA.

## Ownership

Hosted Renovate owns native package managers and GitHub Actions. This repository
owns Nix inputs and files that must change with them, as listed per mode in
`repositories.json`. A target repository must disable Renovate's Nix manager
before onboarding, so the two updaters cannot race.

The target repository owns dependency closure and CI. Add a post-update command
only when one Nix change requires matching generated state. Do not hide project
package management behind a generic controller abstraction.

## Verification

Run targeted Python unit tests and `actionlint` without asking. To run one test, select it by name with `cd tests && PYTHONPATH=.. python3 -m unittest test_automation.AutomationTests.<method>`. The full CI commands are in [Development](README.md#development).

## Live onboarding

Ask before changing the GitHub App installation or dispatching the update workflow. Dispatch can create or refresh pull requests and its default target is `all`. For approved onboarding, dispatch only the named repository and update mode. Verify the App identity, the complete changed-path set, and normal target CI before calling the onboarding complete.

Commits follow `skill://commit-policy`.
