# sonder-ci-device

Disposable Android CI test device for the Sonder app, running on
GitHub Actions. This is a test rig, not a personal cloud phone:
every run boots a fresh emulator, installs the APK under test,
runs automated UI checks, uploads screenshot/recording evidence,
keeps the device reachable briefly for interactive inspection,
and destroys everything when the job ends.

## How a session works

1. Trigger the **Sonder Android UI CI device** workflow manually
   (Actions tab → Run workflow) with:
   - `apk_url`: direct download URL of the **x86_64** APK under test
     (the emulator is x86_64; arm64-only builds will not install).
     APKs are supplied as release assets or temporary links, never
     committed to this repository.
   - `duration_minutes`: interactive session length after checks
     (10–100, default 60). The whole job is capped at 120 minutes.
   - `android_version`: 13.0 (default) or 14.0.
2. The workflow boots `budtmo/docker-android` with KVM, installs
   the APK, launches Sonder, unlocks with the local test PIN,
   screenshots each stop, records a swipe sequence, and uploads
   everything as the `sonder-ui-evidence-<run>` artifact.
3. Interactive access (see the run's step summary for the address):
   - Preferred: **tailscale** — the runner joins the tailnet as
     `sonder-ci-<run>`; open `http://<tailnet-ip>:6080` for noVNC
     or `adb connect <tailnet-ip>:5555`. Requires the `TS_AUTHKEY`
     repository secret.
   - Temporary fallback: cloudflared tunnel behind a basic-auth
     reverse proxy (user `sonder`, password in the `VNC_PASSWORD`
     secret, never printed). Used only until tailscale is set up.
4. When the session timer ends (or the run is cancelled), the
   runner and emulator are destroyed. Nothing persists.

## Ground rules

- CI testing of our own app only; low frequency, short sessions.
- No real accounts, no private data, no production credentials
  ever enter the emulator.
- Secrets (`TS_AUTHKEY`, `VNC_PASSWORD`) live in repository
  Secrets only; they are never committed or printed to logs.
- Emulator frame rate / glass rendering is not a real-device
  measurement; visual sign-off still happens on real hardware.
