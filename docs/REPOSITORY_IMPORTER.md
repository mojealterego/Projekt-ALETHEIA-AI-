# Pinned repository source import

## Purpose

ALETHEIA imports a selected set of regular Git blobs from one immutable commit into its local Evidence Ledger and content-addressed artifact store. The import is a provenance operation only. It does not execute source files, install a toolchain, certify a proof, approve a license, or promote a claim status.

The importer has four boundaries:

1. `RepositorySnapshotSource` obtains an authenticated, read-only snapshot from a source provider.
2. `GitRepositorySnapshot` validates the full recursive Git tree and the locally hydrated blob bytes.
3. `RepositorySnapshotImporter` applies the explicit path/resource policy, persists selected blobs by SHA-256, and appends one `OPEN` evidence record.
4. `SQLiteEvidenceRepository` stores the append-only event; `FilesystemArtifactStore` stores immutable artifact bytes.

## Integrity contract

The source request requires a full lowercase 40-character commit SHA. Branch and tag names are rejected.

The GitHub adapter:

- requests only the fixed `https://api.github.com` host;
- uses a bearer token from `GITHUB_TOKEN` or `GH_TOKEN`, never a command-line option;
- disables environment proxies, rejects redirects, and uses TLS 1.2 or newer;
- rejects truncated recursive trees, duplicate JSON object keys and non-standard JSON constants;
- bounds response sizes, tree entries, selected blob count, per-blob bytes and aggregate blob bytes;
- retrieves selected blob objects by the SHA stated in the pinned tree;
- returns a domain snapshot that independently re-computes Git tree and Git blob identities.

Git object SHA-1 is used only to validate the upstream Git object format. Every imported artifact is additionally keyed and rechecked with SHA-256 in the local artifact store.

The import service checks that the returned owner, repository, commit and `commit:<sha>` ref exactly match the request. The set of hydrated blob paths must exactly equal the explicit `--include` selection. An adapter cannot silently add or omit files.

## NME import profile

The New Math Engine profile uses generic repository path prefixes:

- `README.md`
- `releases/`
- `src/`

Every imported file must still be listed explicitly with `--include`. The profile limits one import to:

| Limit | Value |
|---|---:|
| Full tree entries | 10,000 |
| Selected regular blobs | 64 |
| One blob | 2 MiB |
| Total selected blobs | 8 MiB |

Absolute paths, parent traversal, backslashes, control characters, symlinks and Git submodule/gitlink objects are not accepted as import artifacts. The full tree still records their object metadata if present, but only selected regular blobs can be persisted.

## Local setup

Install ALETHEIA in the local environment:

    python -m pip install -e .

Set a read-only GitHub token in the process environment. Do not pass it as a command-line argument, put it into a manifest, or commit it:

    export GITHUB_TOKEN

The token must be able to read the selected repository. For a private source repository, the user must authorize that read access locally.

## Import command

Use a full commit SHA obtained from the source repository and list each selected file explicitly:

    aletheia-import-nme \
      --owner "$NME_OWNER" \
      --repository "$NME_REPOSITORY" \
      --commit "$NME_COMMIT_SHA" \
      --include README.md \
      --include releases/"$NME_RELEASE_FILE" \
      --include src/"$NME_SOURCE_FILE" \
      --database ./var/aletheia.sqlite3 \
      --artifact-store ./var/aletheia-artifacts

The `NME_*` values and selected paths are supplied by the local operator. The importer refuses moving branch names in place of a commit SHA.

New CLI-created database and WAL files are opened under process umask `077`. The filesystem artifact store creates a private directory, private shard directories and non-world-readable artifact files. Existing local directories keep their existing permissions; operators must protect pre-existing paths accordingly.

## Evidence semantics

A successful import creates one `EvidenceRecord`:

- kind: `DEFINITION`;
- status: `OPEN`;
- producer: `aletheia.repository-snapshot-importer.v1`;
- identity: repository, pinned commit and canonical snapshot fingerprint;
- provenance: full tree SHA, selected Git blob SHAs, SHA-256 artifact digests and sizes.

The record stores `source_code_executed=false` and `trust_status_promoted=false`. The selected artifacts are kept by SHA-256. A repeated import of the same snapshot and same selected blob set returns the original ledger event with `REPLAYED`; a different selection produces a different snapshot identity.

A source manifest, release label, checksum file, test report or successful metadata import is not a mathematical proof. A v64/v65 label or a declared verifier build is source data only. ALETHEIA must preserve the source's verification state and independently replay certificates before any claim can be promoted.

## Failure and retry

A transport error, rate limit, missing blob, SHA mismatch, truncated tree, invalid path, disallowed path, size overflow or artifact-store mismatch stops the import before a ledger event is appended. If artifacts were already written before a later ledger failure, they remain immutable and unreferenced; repeating the same import can safely reuse them.

HTTP status 408, 425, 429, 500, 502, 503 and 504 are marked retryable by the adapter. The CLI reports a sanitized error and exits non-zero. The operator may rerun the same pinned command; deterministic idempotency prevents a second ledger event.

## Not implemented by this importer

- Automatic discovery or import of every repository file.
- License interpretation or redistribution approval.
- Build/runtime fingerprint verification.
- Running Python, Lean, Rocq, shell or other source files.
- NME proof-certificate validation or Lean kernel replay.
- Formal or independent mathematical status promotion.
- Automatic retries that hide source API failures.

These remain separate roadmap gates. The import command must never be treated as proof verification.
