# Release checklist

- [ ] Review changes and security reports; agree on release scope and version.
- [ ] Confirm the target commit has passing CI: lint, Python 3.11-3.13 unit tests, security scan, package build and Docker build. Type checking is currently non-blocking. CI excludes live Houdini integration tests.
- [ ] Verify `pyproject.toml` version matches the intended `v*.*.*` tag and review release notes.
- [ ] Review GitHub private vulnerability reporting availability and the security policy before release.
- [ ] On the intended commit, publish the version tag using the project's authorized release process. `release.yml` builds distributions on a matching tag and attaches them to a GitHub Release; `publish-ghcr.yml` builds and pushes an image on main and matching tags.
- [ ] Verify the release workflow run, tag, commit, attached distributions and GHCR image digest correspond to the intended release. Only a successful main CI run may publish `latest`; tags publish versioned images. Do not treat mutable tags as a provenance guarantee.
- [ ] Record verification results and any manual platform or Houdini test gaps in release notes. The workflows do not currently configure artifact signing or attestations; do not claim cryptographic provenance.
