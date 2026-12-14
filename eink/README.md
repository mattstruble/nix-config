# The forecats e-ink frame

An ESPHome firmware that points a Seeed reTerminal E1002 (Spectra 6 colour
e-paper, 800×480) at the forecats viewer's device file: the panel the nightly
publishes to `http://forecats.mjolnir/panel-<date>-eink.png`, already dithered
to the six Spectra 6 reference colors by the pipeline (`src/forecats-eink`).
The device does no image processing of its own; `epaper_spi`'s
`Seeed-reTerminal-E1002` model maps those reference colors onto the panel's
palette. The upstream project's device config, which this is adapted from, is
`config_examples/seeede1002.yaml` in github.com/jwardbond/forecats.

What this household's device does differently from the upstream one: no Home
Assistant anywhere. The clock is SNTP, the picture is plain HTTP from the
household's own `.mjolnir` zone, and the daily file name is built from the
corrected clock at fetch time because the viewer publishes one file per day
under its own name and offers no stable alias.

## The day, in one paragraph

The device sleeps. It wakes at 04:45 America/New_York on the RTC, syncs its
clock by SNTP (the ESP32-S3's RTC drifts tens of seconds an hour, so the
schedule must run on a network-corrected clock), fetches that day's eink file
at 04:50 with one retry at 05:00, inks it, and sleeps again at 05:02 until
04:45. The fetch times are chosen against the nightly's own worst case — the
CronJob fires at 01:00 and its run may hold the panel until 01:00 + 13200 s =
04:40 — so the first attempt clears it by ten minutes; move them only with
`run.deadlineSeconds` in `k8s/apps/forecats/values.yaml`, not by preference.
A failed fetch leaves the previous picture on the panel, which is the right
failure: the nightly's own alerting (`ForecatsPanelNotDrawn`) is what tells
the household the wall stopped updating.

Three bounds close every other path: an SNTP sync landing past 05:02 (a slow
RTC wake plus a forward correction, or a mid-day wake) fetches and then
sleeps about a minute after the draw; any boot puts the device back in deep
sleep 27 minutes after waking, however the wake happened; and a fetch from an
unsynced clock refuses rather than building yesterday's date. The device is
therefore never awake longer than 27 minutes, and a skipped schedule or an
unreachable NTP server costs a stale day, not a drained battery.

Buttons: the green button wakes the device from deep sleep (and, past the
morning window, fetches the day's panel and sleeps again once it is drawn);
the right white button forces a fetch; the left white button puts it back to
sleep. Two documented costs of the left button: pressed inside the morning
window it ends the day silently — both alerts stay green, since the nightly
succeeded and the probe only tests the path — and pressed before the clock
has ever synced it is refused (the wake bound reclaims the device either
way). For an extended debugging session past 27 minutes, comment the
`sleep_bound` line in `on_boot` and the past-window sleep branch under
`on_download_finished`.

One consequence for OTA: a mid-day wake is shorter than the seventeen-minute
morning window — the device fetches the day's panel and goes back to sleep
about ninety seconds after the draw — so start an OTA upload promptly after
waking.

## Flashing it

ESPHome is not pinned in the flake; run it from nixpkgs.

1. The firmware credentials live in `eink/secrets.sops.yaml`, encrypted with
   sops (age recipients in `.sops.yaml`: the human's key only — no host
   decrypts them, because nothing on the cluster consumes device-firmware
   secrets; ESPHome needs the plaintext only on the machine that flashes).
   Edit them with `just eink-secrets-edit`: an `api_key` (32 bytes base64,
   `openssl rand -base64 32` — it also authenticates WiFi OTA, so there is no
   separate OTA password), the household WiFi credentials, and an
   `ap_password` for the fallback hotspot. The WiFi must be a network that
   can reach mjolnir: the fetch is plain HTTP to the `.mjolnir` zone, so a
   guest or VLAN-isolated SSID validates and never draws a panel.
2. `just eink-secrets` writes the plaintext working copy ESPHome requires
   (the secrets file must be named exactly `secrets.yaml` next to the
   config; it is gitignored). First flash, over USB:
   `nix run nixpkgs#esphome -- run eink/e-ink-frame.yaml`
   Subsequent flashes can go over WiFi through the dashboard (`esphome
   dashboard eink/`) or `nix run nixpkgs#esphome -- run --device <host>
   eink/e-ink-frame.yaml` — OTA needs the device awake, and it is awake for
   only about seventeen minutes a day, so press the green button first.
3. Verify the fetch path from the same network before trusting the device:
   `curl -fsS "http://forecats.mjolnir/panel-$(date +%F)-eink.png" -o /tmp/today.png`
   must return the panel (an 800×480 PNG, six colors), and
   `dig +short A forecats.mjolnir @10.0.0.1` must answer.
   The device resolves `.mjolnir` through the DHCP-provided resolver; if the
   logs show a DNS failure, give the wifi block a `manual_ip` with
   `dns1: 10.0.0.1`.
4. Verify on the device: press the right white button and watch
   `nix run nixpkgs#esphome -- logs eink/e-ink-frame.yaml` — the download
   finishes and the panel redraws.
