# hermes-pushover-deliverables

Pushover deliverables for [Hermes Agent](https://github.com/NousResearch/hermes-agent) — severity-tiered push delivery plus real file attachments, send-only.

Two halves:

- **Four severity-tiered cron delivery platforms.** The cron editor's delivery selector shows one entry per severity, so a job picks an intent by name:

  | Platform | Priority | Sound | Use |
  | --- | --- | --- | --- |
  | `pushover-quiet` | -1 | silent | verification sends, low-signal updates |
  | `pushover-normal` | 0 | account default | normal reports (`deliver=pushover-normal`) |
  | `pushover-high` | 1 | account default | high-priority alerts |
  | `pushover-critical` | 2 | siren | emergency paging — repeats every 60 s until acknowledged or expired |

- **`pushover_send_file` agent tool.** Delivers a finished image (generated art, chart, report render) to the phone as an *actual attachment* — not a URL the device must fetch. Pushover accepts one image per message: png, jpeg or gif, at most 5,242,880 bytes (5.0 MB). The file type is verified by magic bytes, and an oversized or non-image file is rejected with a specific error before any network call.

Outbound-only: Pushover has no inbound message surface, so the plugin never receives anything and needs no authorization policy.

## Install

```shell
hermes plugins install Jessy-Boo/hermes-pushover-deliverables --no-enable
hermes plugins enable hermes-pushover-deliverables
```

`PUSHOVER_USER_KEY` and `PUSHOVER_APP_TOKEN` (both from [pushover.net](https://pushover.net/) — the user key is on your dashboard, the app token comes from registering an application) are prompted at enablement or set afterwards:

```shell
hermes config set plugins.entries.hermes-pushover-deliverables.requires_env.PUSHOVER_USER_KEY <key>
```

Credentials are read exclusively through Hermes's profile-scoped secret route (`agent.secret_scope.get_secret`). The plugin never reads `.env` files or `os.environ` directly, so under a multiplexed gateway each profile resolves its own configured key.

Enable the tool for a session platform with `hermes tools enable pushover_deliverables --platform <platform>`, or list `pushover_deliverables` under `platform_toolsets` in config.yaml.

## Cron delivery

With the plugin enabled, cron jobs deliver by platform name:

```shell
hermes cron add --name nightly-report --schedule "0 7 * * *" --deliver pushover-normal "Summarize overnight events"
```

Each variant's home target defaults to itself; override per variant via the `PUSHOVER_<SEVERITY>_HOME_CHANNEL` environment variables.

**Emergency pushes repeat.** A `pushover-critical` delivery repeats every `critical_retry_seconds` until `critical_expire_seconds` elapses or it is acknowledged in the Pushover app. Deleting the cron job does not stop the repeats. Acknowledge in the app, or cancel remotely using the receipt. Standalone sends return the receipt and gateway sends include it in `SendResult.raw_response`; some callers, including the current cron scheduler and Kanban notifier, discard these results. Both paths also log the receipt at INFO level. Log retention and level must permit recovery:

```
POST https://api.pushover.net/1/receipts/<receipt>/cancel.json
Content-Type: application/x-www-form-urlencoded

token=<app token>
```

## Configuration

Settings (Desktop → Plugins → Pushover Deliverables, or `hermes config set plugins.entries.hermes-pushover-deliverables.settings.<key> <value>`):

| Key | Default | Purpose |
| --- | --- | --- |
| `send_timeout_seconds` | 30 | HTTP timeout for tool sends |
| `critical_retry_seconds` | 60 | emergency push repeat interval (Pushover allows 30–10800) |
| `critical_expire_seconds` | 3600 | emergency push expiry (Pushover allows up to 10800) |
| `default_device` | *(empty)* | restrict deliveries to one named device |
| `sound_quiet` / `sound_normal` / `sound_high` / `sound_critical` | *(empty)* | per-severity sound override; empty keeps the built-in default |

Per-platform overrides (win over the settings above) live in config.yaml:

```yaml
gateway:
  platforms:
    pushover-critical:
      enabled: true
      extra:
        sound: bike            # sound override for this variant only
        device: phone-1        # this variant targets one device
        critical_retry_seconds: 120
        critical_expire_seconds: 7200
```

Priorities are not configurable — the fixed per-severity mapping is the point of the four-platform design.

## Developing

Maintainability gate (unit tests + the same validation catalog CI runs) — this must pass before any code commit counts:

```shell
./scripts/check.sh
```

Tests are stdlib `unittest` (no pytest dependency); they run with the Hermes venv against the Hermes checkout on `PYTHONPATH`. `HERMES_CHECKOUT` overrides the checkout location. Media-kit production notes live outside this repository — see `assets/` for the published bytes only.


## What this plugin does on your machine

- **Network:** sends HTTPS POST requests to `https://api.pushover.net/1/messages.json` only, carrying your app token, user key, message text and, when the `pushover_send_file` tool is used, the image bytes of the file you point it at. No other network calls, no telemetry.
- **Files read:** the one file passed to `pushover_send_file` (read to sniff its type and attach it). Nothing else on disk is touched.
- **Files written:** none. The plugin keeps no state, writes no logs of its own, and runs no background processes.
- **Credentials:** read through Hermes's scoped secret route at send time; never written, logged or echoed by the plugin.

## License

[MIT](LICENSE) — provided as-is, no warranty. Independent implementation; not affiliated with or endorsed by Pushover LLC. Pushover is a product of Pushover LLC.
