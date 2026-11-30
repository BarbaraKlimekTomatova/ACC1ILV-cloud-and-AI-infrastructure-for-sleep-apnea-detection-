# ADR 0014: Container registry and continuous deployment

## Status

Accepted

## Context
Locally the images are built and loaded into kind (`<service>:dev`). For GKE the cluster must pull the
images from a registry, and a new commit should reach the cluster without manual steps, but never with a
model below the F1 gate.

## Options
1. **Docker Hub:** well known, but a second account and access token, and pull limits.
2. **Google Artifact Registry:** close to GKE, but needs a GCP project and service account for every CI run.
3. **GitHub Container Registry (ghcr.io):** in the same place as the code, CI logs in with the built-in
   `GITHUB_TOKEN`, no extra account.

## Decision
We use option 3 with one workflow, `.github/workflows/cd.yml`, on every push to `main`:

1. **model**: train the accurate model and run the F1 gate (`gate.py`, F1 ≥ 0.80). If it fails, nothing is built.
2. **images**: build and push all 8 images `ghcr.io/<owner>/apnea-<service>` with the tags `sha-<commit>` and
   `latest`; the detector image contains the model of step 1 (ADR 0013).
3. **deploy**: `kubectl apply -f k8s/`, then `kubectl set image` to the `sha-` tag and wait for every rollout.
   Runs only if the secret `KUBE_CONFIG` exists, in the GitHub environment `production` (can require an approval).

The test workflows (one per service, `kafka-messages`, `monitoring`, `k8s-base`, `k8s-e2e`) run on every
push and pull request before.

## Consequences
- Every running pod can be traced to a commit (`sha-` tag, OCI labels) and to a model version.
- Rollback: `kubectl rollout undo` or `kubectl set image` to an older `sha-` tag.
- Without `KUBE_CONFIG` (forks, the course repository) CD only builds and pushes; the run stays green.
- The kind workflow keeps building `:dev` images locally, so it does not need the registry.
- doc/gcp-architecture.md (draft) names Artifact Registry. GKE can pull from ghcr.io as well (public
  packages, or an `imagePullSecret` with a read-only token); moving to Artifact Registry later only changes
  the `REGISTRY` and the login step of `cd.yml`.
- The current GCP deployment is kind on one VM (ADR 0015). Its API server is only reachable on the VM, so the
  deploy step does not run there; we deploy with `k8s/apps.sh` on the VM.
- Building 8 images on every push to `main` costs CI energy; the build cache (`type=gha`) and the
  `paths` filter keep it small, and pull requests only run the tests.
