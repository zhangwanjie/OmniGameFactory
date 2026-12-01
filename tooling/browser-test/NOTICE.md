# Browser runtime

Playwright is pinned to 1.64.1. The official Noble image is pinned by digest in
`image-lock.json`; it supplies ARM64 Chromium and native libraries. npm dependencies
are installed with `--ignore-scripts`, only during deployment preparation.

`seccomp-profile.json` is derived from Microsoft Playwright v1.64.1:
https://github.com/microsoft/playwright/blob/v1.64.1/utils/docker/seccomp_profile.json
Copyright Microsoft Corporation, Apache License 2.0.
https://github.com/microsoft/playwright/blob/v1.64.1/LICENSE

The profile keeps the default deny action and permits user namespace creation for
Chromium sandboxing. Containers use a non-root UID, no network, read-only root and
input mounts, no capabilities, no-new-privileges, private IPC and resource limits.
The only writable host mount is the newly allocated browser evidence directory.

Local modification: permit the `chroot` syscall without a container capability
condition. The upstream conditional rule is removed by `cap-drop=ALL`, but Chromium
needs this call inside its own user namespace to finish dropping filesystem access.
Kernel capability checks still apply. The outer container receives no capabilities;
preflight verifies its effective/permitted/bounding sets are zero before any game.
