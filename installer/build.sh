#!/usr/bin/env bash
# Build the installer people download: dist/razerhub-installer-<version>-x86_64.tar.gz
# Done on Ubuntu 22.04, so that it also starts on distributions with an older C library.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(dirname "$here")"
cache="${XDG_CACHE_HOME:-$HOME/.cache}/razerhub-installer-build"
mkdir -p "$cache" "$root/dist"
podman build -q -t razerhub-installer-builder - >/dev/null <<'IMAGE'
FROM docker.io/library/ubuntu:22.04
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends curl ca-certificates gcc libc6-dev >/dev/null
RUN curl -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain stable >/dev/null
ENV PATH=/root/.cargo/bin:$PATH
IMAGE
podman run --rm --security-opt label=disable -v "$root":/src:ro -v "$cache":/cache \
  -e CARGO_TARGET_DIR=/cache/target -e CARGO_HOME=/cache/cargo -e RUSTUP_HOME=/root/.rustup \
  -w /src/installer razerhub-installer-builder cargo build --release --locked
version="$("$cache/target/release/razerhub-installer" --version)"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
install -m755 "$cache/target/release/razerhub-installer" "$stage/razerhub-installer"
tar -C "$stage" --owner=0 --group=0 -czf "$root/dist/razerhub-installer-$version-x86_64.tar.gz" razerhub-installer
(cd "$root/dist" && sha256sum "razerhub-installer-$version-x86_64.tar.gz" | tee "razerhub-installer-$version-x86_64.tar.gz.sha256")
