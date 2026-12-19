# ValidatorWatch

ValidatorWatch is a status page for one PulseChain validator machine. It shows whether the PC, geth, the beacon, the validator client, and mev-boost are up, plus peer counts, the public IP, and a simple internet check. It only watches the machine it runs on. Host control is disabled unless you install the optional helper separately.

![ValidatorWatch dashboard with illustrative sample data](image.jpg)

*Sample data with optional host controls enabled.*

## Install

On the validator machine:

```bash
git clone https://github.com/hexglenn/validatorwatch ~/validatorwatch && bash ~/validatorwatch/install.sh
```

That clones into `~/validatorwatch`, writes a default `.env` if you do not have one, and starts the dashboard. Running it again is safe: it updates the checkout, migrates legacy defaults and keeps custom values, and rebuilds. It does not start a No-IP updater.

`install.sh` clones from GitHub unless you set `VALIDATORWATCH_REPO`:

```bash
VALIDATORWATCH_REPO='https://example.com/validatorwatch.git' ./install.sh
```

To put the files somewhere else, clone that path and run the script that lands there:

```bash
git clone https://github.com/hexglenn/validatorwatch /opt/validatorwatch && bash /opt/validatorwatch/install.sh
```

## Open the dashboard

On the validator machine, open `http://127.0.0.1:8090`.

From another computer on your network, open `http://<that-machine-ip>:8090`. The install script prints the address when it finishes.

There is no login. Do not forward this port to the internet. If another machine on your LAN cannot connect, allow the port from your own subnet only. The [technical notes](docs/TECHNICAL.md) have a ufw example.

## Terminal dashboard

These two screens show the Ubuntu terminal client in a 68-column by 17-row window with sample data and privacy mode enabled. Colors depend on your terminal theme.

![Terminal overview with a reboot notice, running containers, peers and disk forecast](terminal-overview.png)

Press **Space** to cycle to the validator details.

![Validator terminal page showing votes, estimated voting yield, missed attestations and block history](terminal-validator.png)

Run `validatorwatch` from your home directory or any SSH shell. The installer links the command into `~/.local/bin` and preserves existing commands. If your current shell has not picked up that directory, run `~/.local/bin/validatorwatch` or `python3 ~/validatorwatch/watch.py`. Ubuntu Python 3 provides the terminal libraries. No desktop or pip installation is needed.

The terminal uses the running dashboard’s loopback API and the port from the checkout’s `.env`. Use `--port 8090` to override it. Each refresh takes a new reading about every ten seconds. The display wraps and paginates on resize. Overview comes first, followed by validator duties and earnings. Private mode is on by default.

| Key | Action |
| --- | --- |
| Right, Down, Space or Tab | Next page |
| Left, Up or Shift+Tab | Previous page |
| p | Toggle addresses, fee balances and container logs |
| r | Refresh |
| q, Escape or Ctrl+C | Quit |

Use `validatorwatch --once` for a plain ASCII snapshot. Piping the command also selects this mode. Add `--show` only if the output can safely contain personal information. Terminal monitoring is read-only. Use the web dashboard for operations.

## Configuration

Settings live in `~/validatorwatch/.env`. The usual names for a single validator are already filled in:

```bash
CONTAINER_GETH=geth
CONTAINER_BEACON=beacon
CONTAINER_VALIDATOR=validator
CONTAINER_MEVBOOST=mev-boost
BIND_ADDRESS=0.0.0.0
PORT=8090
GETH_P2P_PORT=30303
BEACON_P2P_PORT=12000,13000
BEACON_API=http://127.0.0.1:3500
```

Change the `CONTAINER_*` lines if `docker ps` shows different names. `PORT` is the dashboard. If something else is already on 8090, pick another port, such as `8091`. `GETH_P2P_PORT` and `BEACON_P2P_PORT` are the peer ports you forward; the page names them on the chain cards. Use `12000,13000` when the beacon listens on both.

After you edit `.env`, run the update command below. Every other setting, including beacon and geth URLs, is listed in `.env.example` and in the [technical notes](docs/TECHNICAL.md).

## Validator activity

Use **Light** or **Dark** to switch themes. **Hide info** requests a redacted snapshot without the hostname, LAN addresses, public IP history, advertised IP, fee recipient addresses and balances, DDNS, container logs or disk paths. Both preferences persist in this browser. Hide the browser address bar separately when sharing your screen. Anyone who can reach the dashboard can still request the regular API.

The scheduled count comes from Prysm’s latest epoch schedule. With one validator client the dashboard checks local Prysm metrics on port 8081. When the active and exiting counts match the schedule, it shows scheduled / reported keys and separates pending, deposited and unknown keys. A missing or inconsistent reading leaves only the scheduled count. Set `EXPECTED_VALIDATORS` in `.env` to override the denominator, including for multiple clients. Assigned duties alone cannot confirm that each validator signed.

The banner shows **Healthy**, **Notice**, **Warning**, **Down** or **Unknown**. Ubuntu’s reboot request produces a lime-green **Notice**. Cumulative inclusion, source, target or head rates at or below 90% produce warnings. A critical condition takes priority. The Ubuntu package count is cached and its age appears beside it.

**Net balance since launch** can fall when rewards are withdrawn. Daily voting rewards, APR and APY use only attestation rewards minus penalties from complete recent epochs. These estimates exclude proposals, sync committees, execution fees and MEV. A dash means unavailable. See [calculation details](docs/TECHNICAL.md#pulsechain-readings).

USD values use a recent PLS quote from CoinGecko or a WPLS/USDC estimate from DEX Screener. The card shows the source and time. These are current conversions, including for the historical balance change. Set `PLS_USD=off` to disable public price requests.

## Fee recipients and network checks

**Fee recipients** shows progress toward 32,000,000 PLS for each distinct `--suggested-fee-recipient` in the beacon and validator Docker arguments. A shared address gets one progress bar. The balance comes from synced local geth on PulseChain mainnet. It includes all funds in the account. Withdrawals can go to a separate address, and validator-specific overrides may route fees elsewhere. Allow extra PLS for gas. The dashboard never initiates a deposit.

**Public IP** compares the current IPv4 with the beacon’s `--p2p-host-ip` or, if absent, the IPv4 records for `--p2p-host-dns`. A match on any record is enough. **Ignore this mismatch** clears just that warning in this browser. Choose **Restore IP warning** to undo it. A changed address or dashboard service restart resets the acknowledgement.

## Duty history and disk forecasts

Docker Compose enables background sampling even while the browser is closed. Open the dashboard to see brief celebrations for newly detected proposer selections and sync committee membership. Reduced motion settings are respected.

- **Missed attestations** shows exact misses in complete observed epochs over the last 24 hours. Expand recent misses for the epoch breakdown. Gaps in monitoring or incomplete logs can reduce coverage.
- **Block proposals** tracks scheduled, submitted and explicitly failed proposals over 30 days. Submission alone cannot prove the block was accepted. **Sync committee** needs per-account Prysm metrics. Times show when ValidatorWatch first observed each event.
- **Disk free** estimates time remaining from up to seven days of readings. It needs at least 24 hours of data and warns when a disk could fill within 14 days. Large downloads or cleanup can temporarily skew the trend.

See [collection and retention details](docs/TECHNICAL.md#local-observations).

## Start a stopped container

Use the same [host setup and SSH tunnel](#optional-host-reboot) as reboot. If the earlier reboot helper is already installed, rerun `sudo bash ops/enable-reboot.sh` once after the update. It preserves your code and registers current Docker IDs. Review the containers before registration. Repeat registration after replacing a container or adding MEV-Boost.

On the loopback dashboard, **Start** replaces the status badge on a registered exited container. It starts only that existing container. Running, paused, restarting or missing clients have no action. Enter the same host confirmation code for each attempt. Verify the resulting logs and health.

1. Start **geth** first. **Beacon** requires geth to be running.
2. **MEV-Boost** can start independently. Check it before signing if you rely on a builder.
3. **Validator** requires running dependencies and a fresh, synced, non-optimistic beacon on local REST port 3500. Confirm that the original slashing protection database is intact and that the keys are inactive everywhere else. If you cannot verify this, leave it stopped. A local check cannot detect every other signer. See [duplicate signing risks](https://docs.ethstaker.org/help/slashing-explained/).

## Optional host reboot

This feature is for Ubuntu with systemd, Docker Engine and the standard `validator`, `beacon` and `geth` names. The dashboard shows each container’s restart policy. Check that Docker starts on boot and all three policies are `always`. Confirm the host can boot unattended, any chain storage mounts automatically and SSH will be available after boot. You may miss duties during maintenance.

After updating the dashboard, run the following on the host once. The setup checks prerequisites and installs a root-owned helper. It leaves Docker policies unchanged and does not initiate a reboot.

```bash
cd ~/validatorwatch
sudo bash ops/enable-reboot.sh
sudo cat /etc/validatorwatch/reboot.code
```

Keep the confirmation code private. On your remote computer, open an SSH tunnel using your Ubuntu username and host address. Use remote port 8090 unless you changed it.

```bash
ssh -N -L 127.0.0.1:18090:127.0.0.1:8090 user@validator-host
```

Keep the terminal open. Visit [the forwarded dashboard](http://127.0.0.1:18090) in your browser. Under **Ubuntu updates**, choose **Restart host**, enter the helper code and confirm. Never enter your sudo password in the dashboard. Direct LAN requests cannot trigger a reboot. Keep the dashboard port off the public internet.

The helper checks all three clients again, stops validator, beacon and geth in order, and requests a reboot. It keeps containers and images intact. Reconnect the tunnel after boot and verify container status, peers, sync and new attestations. Docker restarts clients independently and does not guarantee readiness or startup order. See the [recovery notes](docs/TECHNICAL.md#reboot-helper).

## Optional MEV-Boost

After starting the dashboard, the installer checks Docker names, images and ports, the local executable, systemd units, the installation directory, TCP 18550 and the local builder status endpoint. Custom setups can evade these checks. Press Enter to skip. Noninteractive runs skip installation.

Choosing yes downloads [Vouchrun’s PulseChain Compose file and example configuration](https://github.com/Vouchrun/mev-boost/tree/pulse/ops) to `~/mev-boost` and starts that separate service. Review the relay and bid settings before opting in. Check `docker logs --tail 30 mev-boost` and verify the beacon and validator builder settings separately. This installer leaves both clients untouched.

## Update and stop

For routine updates after setup, pull the latest code and rebuild the dashboard.

```bash
cd ~/validatorwatch && git pull --ff-only && docker compose up -d --build
```

When upgrading from an older version, run the updated installer to migrate legacy port and beacon defaults, install the terminal shortcut and check for optional MEV-Boost. It also pulls and runs the same Compose build. Pulling first ensures the current installer is the one that runs.

```bash
cd ~/validatorwatch && git pull --ff-only && bash install.sh
```

Both paths leave the privileged host helper alone. If you use [Start or reboot](#start-a-stopped-container), run `sudo bash ops/enable-reboot.sh` from the checkout for initial setup, helper changes or container replacements. A routine dashboard update does not require re-registering unchanged clients.

Follow the logs:

```bash
cd ~/validatorwatch && docker compose logs -f validatorwatch
```

Stop the dashboard without removing it:

```bash
cd ~/validatorwatch && docker compose stop
```

Start it again with `docker compose start` from that same directory, or run `install.sh`.

## Optional: No-IP

You do not need this if your firewall already updates your hostname.

ValidatorWatch can check a hostname. It does not update No-IP. To keep a No-IP name pointed at this machine, use No-IP's own image, `ghcr.io/noipcom/noip-duc:latest`. The steps, including the `docker run` command, are in the [technical notes](docs/TECHNICAL.md#optional-keep-a-no-ip-hostname-updated). Leave that container off unless you want it. `install.sh` does not start it.

## For developers

Build, configuration reference, peer checks, colors, security, and troubleshooting: [docs/TECHNICAL.md](docs/TECHNICAL.md). The license is [MIT](LICENSE).
