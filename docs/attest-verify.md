# ci-attest-verify -- a consumer's git pins checked against their build provenance

A consumer that pins a package by git tag in `[tool.uv.sources]` installs whatever commit that
tag names on the day it locks. A producer whose release workflow signs SLSA build provenance for
every artifact (`actions/attest`, the public Sigstore instance -- free on a public repository)
says WHICH commit, from WHICH workflow, under WHICH tag, each artifact was built. This tool joins
the two: every (tag, commit) the consumer's `uv.lock` pins from `--repo` must have a release
whose artifacts verify against

- `--signer-workflow` -- built by the producer's release workflow (default
  `OWNER/NAME/.github/workflows/release.yml`), not by any workflow of that repository;
- `--source-ref refs/tags/<tag>` -- from that tag;
- `--source-digest <commit>` -- from THE commit the consumer's lock installs.

So a tag moved after release, a release built somewhere else, an artifact swapped, or a release
that was never attested all fail it. The cryptography is the GitHub CLI's (`gh attestation
verify`); this module only decides what to verify, reading `uv.lock` with `tomllib`.

```
ci-attest-verify --repo OWNER/NAME [--lock uv.lock] [--signer-workflow W] [--since ISO]
ci-attest-verify --selftest   # a synthetic lock on an in-process fake gh: verified 0, tampered 1, blind 2
```

`--since` is the producer's attestation start: a release PUBLISHED before it predates the attest
step, so a missing attestation there is reported (`predates`, a notice in Actions), not failed. A
release after it must verify. An old release that does verify still reads `verified`.

| exit | meaning |
|---|---|
| 0 | every pin verified, or predates `--since` |
| 1 | a pin failed: an artifact that does not verify, a tag with no release, a release with no wheel or sdist |
| 2 | could not look: no lock, no `gh` on PATH, a release read or download that failed, nothing pinned from `--repo`, a git pin with no tag or commit (a `rev`/branch pin has no release to verify) |

## In a workflow

`gh` needs a token for the API reads (any token: the producer is public). The job token is enough:

```yaml
- uses: mjdevaccount/ci-kit@v1
  env:
    GH_TOKEN: ${{ github.token }}
  with:
    tool: ci-attest-verify
    args: --repo mjdevaccount/groundwork --since 2026-12-02T03:00:00Z
```

Hosted runners carry `gh`; a self-hosted runner without it is exit 2, never a pass.

## What it does not cover

- Index (PyPI) pins: those carry PEP 740 attestations, verified by the index tooling, not here.
- The bytes uv actually built: uv builds the git source at the locked commit, so the check is on
  the COMMIT (the attestation's source digest), which is what that build came from. The
  artifacts verified are the release's, the evidence that this commit went through the pipeline.
