# Symynelec Window Camera 2K notes

Use these notes with `configs/cameras/symynelec_window2k_t31l_sc231hai_atbm6062cu`.

## Confirmed hardware

- T31L, SC231HAI, ATBM6062CU Wi-Fi, 8 MiB SPI NOR.
- Wi-Fi power is GPIO 6, active high.
- Blue status LED is GPIO 9, active low.
- Reset button is GPIO 14, active low. A 5-second hold resets Wi-Fi settings; a 20-second hold wipes settings.
- Speaker amplifier enable is GPIO 7, active low. Mic and speaker were confirmed functional during device checks; profile persistence of the amp setting still needs verification.

## Video and Raptor

- Keep ISP channel 0 pre-dequeue disabled. The factory 20 ms / 540-line setting leaves too few buffers for Raptor's normal two-buffer startup.
- Set `RAPTOR_SENSOR_NAME="sc231hai"`, I2C address `0x30`, adapter `0`, and stream0 to 1920x1080. This sensor driver omits the `/proc/jz/sensor/sensor0` fields Raptor normally reads. Without the explicit stream0 size, stream1's 640x360 scaler is not enabled and the substream/JPEG preview is green.
- ISP clock is 220 MHz and the sensor starts with `shvflip=1` on the tested board.
- The preview stream selector must remain changeable while WebRTC is connected. Its change handler tears down the current session and starts the selected stream; disable the selector only while that restart is in progress.
- The running image had no MMC host, `/dev/mmc*` block device, or SD-card kernel messages. The camera profile had no MMC0 or SD-card support configured. It now enables MMC0 PB 4-bit plus the SD automounter, matching related T31L profiles; the physical slot pin routing remains to be verified after rebuilding.

## Build and deploy loop

- The configured remote Docker daemon is selected by the existing `DOCKER_HOST`, `DOCKER_TLS_VERIFY`, and `DOCKER_CERT_PATH` environment. Do not put its TLS credentials in scripts.
- Container `symynelec-build-v1` has the firmware checkout at `/home/me/thingino/source` and the extracted camera vendor files in its persistent volume.
- Run `scripts/build-symynelec.sh` from any directory. It checks that the container checkout is an ancestor of this branch's upstream base, transfers branch and working-tree changes, cleans the kernel build to apply profile-level kernel options, runs Buildroot `all`, repacks, and copies the camera image next to the firmware checkout. An optional first argument sets the output path.
- In the current builder checkout, top-level `make fast` only refreshed config and repacked existing outputs; it did not run Buildroot `all`. The script uses `make defconfig`, runs `br-all`, and repacks. It only dircleans Linux when the MMC symbols are missing from the existing kernel `.config`.
- The script sets `PRISTINE=1`; it does not package the user's private build overlay or Wi-Fi credentials. It only builds and copies the image; it does not flash or OTA the camera.
- For a Web UI-only edit, deploy the individual file to `/var/www` with `scp -O` to try it quickly. The camera's writable overlay keeps that edit across reboot, but firmware rebuilds need the source edit too. Preserve generated asset tags in HTML when deploying built files.
- Do not copy the entire local checkout over the builder volume: it contains other user changes. The rebuild script transfers only files changed from the shared upstream base plus untracked, non-ignored files.
- This camera reports 36 MiB RAM and has an 18 MiB `/tmp` tmpfs. Keep uhttpd CGI concurrency at six; a configured `-n 20` bypasses the init script's low-memory default and leaves room for too many concurrent CGI shells. Manual firmware upload uses 128 KiB resumable chunks, a per-request lock, final SHA-256 verification, and a detached flash job with polled progress. Use /tmp on this board. Both Web UI and SCP writes to the installed SD card returned different data. Check memory and offer to pause Raptor if needed. Verify each chunk before and after writing, then independently verify the full image. An idle paused upload expires after five minutes. Do not return to one long browser POST or tie flashing to the HTTP connection.

## Skill summaries

- **Thingino development:** treat hardware settings as measured facts; use the profile for board-specific policy, keep camera shell scripts POSIX/BusyBox compatible, and verify changes on the target hardware.
- **Build and OTA:** use `CAMERA=<profile> make fast` for incremental builds and package-specific rebuild targets for package-only work. Inspect user configuration before an OTA; a pristine image may omit network credentials. A successful build does not authorize flashing.
- **Web UI iteration:** HTML, JS, CSS, and CGI under the Web UI package can be copied to `/var/www` for fast checks. Use `scp -O` with Dropbear. Hard refresh after replacing HTML/JS because browsers can retain cached assets.
