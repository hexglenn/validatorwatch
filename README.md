# ValidatorWatch

ValidatorWatch monitors one PulseChain validator host, its clients and their duties. The web dashboard and terminal show health, balances and recent activity. Host controls are optional.

## TL;DR — Install or update

Run this in Bash on the validator host as your normal user with curl, Git and Docker Compose access. It downloads and runs [install.sh](install.sh), which installs into `~/validatorwatch` or updates that checkout.

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/hexglenn/validatorwatch/main/install.sh)
```

Press **Enter** for standard monitoring and local-only access on a fresh install. Open **http://127.0.0.1:8090** on the host or type **`validatorwatch`** after logging in again. On updates, Enter keeps your current settings.

For a trusted LAN, answer **y** at **Allow LAN monitoring?** and open `http://<validator-IP>:8090`. The dashboard has no login. **Never expose it to the internet.**

## Before you install

> [!CAUTION]
> **Never expose ValidatorWatch to the public internet.** Do not port-forward TCP **8090** or **8091**, publish them through a public proxy or tunnel, or allow public access to a custom dashboard port. These ports are separate from the peer ports used by geth and Beacon.
>
> **The dashboard has no login.** Anyone who can reach the dashboard can request the full status, including IP addresses, validator counts, balances, fee recipient addresses and filtered logs. **Hide info** protects what you share on screen. The confirmation code protects host actions only.

**Use at your own risk.** Blocking inbound connections to both dashboard ports on every external interface prevents direct remote access through those ports. Local users, software on the host and any configured proxies or tunnels may still reach the dashboard. Verify your network settings before relying on them. You are responsible for protecting your validator, signing keys and host.

> [!TIP]
> **Prefer least privilege?** Choose [basic monitoring without Docker access](#basic-monitoring-without-docker-access) if you only need system health and reachable client APIs. It runs as a regular Linux user without sudo, Docker group membership or host controls. The [full Compose installation](#full-monitoring-with-docker) adds container and validator log data and has root-equivalent Docker access even with host controls disabled.

## Before you install

1. **Isolate the validator.** Use [network segmentation](https://www.cisa.gov/sites/default/files/2023-01/layering-network-security-segmentation_infographic_508_0.pdf) to put it on a dedicated network or VLAN. Block access from everyday PCs, guest Wi-Fi and Internet of Things (IoT) devices such as cameras and smart TVs. Enforce separation with firewall rules between networks. Allow management traffic only from a trusted admin device.
2. **Start with local access.** Fresh installs default to local-only HTTP. If you opt into LAN access, other devices can reach the dashboard even without router port forwarding. For remote access, use [SSH forwarding](#local-or-ssh-access).
3. **Keep host controls disabled unless needed.** If enabled, Start, Install updates and Restart host can affect validator uptime. Protect the reusable confirmation code like a password. Review the source before installing or updating because the full Compose setup has privileged [Docker and host filesystem access](docs/TECHNICAL.md#security).

| Dashboard port | Who can use it | Recommended setup |
| --- | --- | --- |
| TCP 8090 · HTTP | Every device that can connect can read monitoring data in cleartext. Remote HTTP controls are disabled. | Bind to `127.0.0.1` and use it locally or over SSH. |
| TCP 8091 · optional HTTPS | Allowed LAN clients can read the dashboard without a login. Host actions also require the code. | Leave off unless needed. Restrict the firewall to trusted admin devices and [verify the certificate fingerprint](#direct-lan-access). |

**Already installed?** Set `BIND_ADDRESS=127.0.0.1` in `~/validatorwatch/.env` and run `cd ~/validatorwatch && docker compose up -d` to limit HTTP. **HTTPS is independent.** If previously enabled, [check both listeners and disable LAN HTTPS if needed](docs/TECHNICAL.md#verify-dashboard-access). Declining a helper update leaves existing controls in place.

![ValidatorWatch dashboard with illustrative sample data](image.jpg)

*Sample data with optional host controls enabled.*

## Install

### Full monitoring with Docker

Use the [install or update command](#tldr--install-or-update) above.

**Press Enter at the prompts for standard monitoring with local-only access.** Both installation modes include the same monitoring features.

| Choice | What happens |
| --- | --- |
| **1. Standard monitoring (default)** | No sudo prompt. A fresh installation has no host controls. An update preserves existing controls and LAN settings. |
| **2. Monitoring + host controls** | Adds Start, Install updates and Restart host. Choose local/SSH or LAN HTTPS, then authorize setup with sudo. The helper sets geth, beacon and validator to restart automatically. Verify that no other machine signs with these keys. |

At **Allow LAN monitoring?**, press **Enter** for local-only HTTP (`http://127.0.0.1:8090`) or type **y** to allow monitoring from private IPv4 networks (`http://<validator-IP>:8090`). The installer saves your choice before starting the dashboard. Unattended fresh installs stay local. On updates, Enter keeps your current HTTP setting.

At **Use public history?**, press **Enter** to keep history local on a fresh install. Choose **Y** to fill gaps in sync committee and first attestation history and accelerate proposal searches. [Review privacy and request volume](#optional-public-history) before enabling public history. On updates, Enter keeps your choice and **N** disables future public history requests.

LAN monitoring has no login or encryption. Limit access with your firewall. The installer does not open firewall ports. Optional HTTPS on 8091 is configured separately in option 2. You can keep HTTP local and use HTTPS for LAN access. Selecting local-only HTTP does not turn off previously enabled HTTPS.

The terminal shortcut defaults to Yes. Optional MEV-Boost installation defaults to No and is offered only when no existing installation is detected. Neither choice requires the host controls helper.

**Already installed?** Run `cd ~/validatorwatch && git pull --ff-only && bash install.sh` to see the menu again. Press **Enter** to keep the current setup. Choose [option 2](#optional-host-reboot) to refresh the helper or configure LAN HTTPS.

**3. Remove host controls** appears only when an installation is detected. Confirm with **y** and sudo to remove Start, Install updates, Restart host, the confirmation code and LAN HTTPS credentials. The installer restarts only ValidatorWatch. HTTP monitoring and its bind address, history, firewall rules and Docker restart policies stay unchanged. Re-enabling controls creates a new code and any new HTTPS certificate needs verification.

## Open the dashboard

**Upgrading from the earlier port layout?** Use HTTP on 8090 for monitoring and HTTPS on 8091 for LAN controls. Run the [installer](#optional-host-reboot) to migrate the old HTTP default and choose the HTTPS access scope. Existing HTTPS configurations default to the host subnet. Changing the scope alone preserves the certificate.

On the validator machine, open `http://127.0.0.1:8090`.

From a trusted admin computer, use [SSH forwarding](#local-or-ssh-access) or explicitly enable [direct LAN HTTPS](#direct-lan-access). With HTTPS enabled, you can keep HTTP local. The HTTPS subnet setting never restricts HTTP. A compromised device on an allowed network can read sensitive information and reach the control endpoints. Use the [firewall and access checks](docs/TECHNICAL.md#verify-dashboard-access) before relying on network isolation.

Use the up and down buttons beside any section heading to arrange the dashboard. Each browser remembers the order separately for HTTP and HTTPS. Status and alerts stay at the top.

## Terminal dashboard

For a single validator client, a terminal at least **114 columns by 34 rows** opens a nine-card dashboard. The three oversized readings show scheduled validators, elapsed time since the last attestation and inclusion percentage. The slim segmented numbers use colored cells and UTF-8 half blocks, with compact digits for narrow cards or ASCII terminals. SSH leaves font size under your terminal’s control. In Windows Terminal, use **Ctrl + Plus** to enlarge all text.

![Large terminal dashboard with colored cards and oversized counters, sample data](terminal-dashboard.png)

When the overall status is **Down**, panel outlines and primary text turn red on the web and in color terminals. Individual health readings keep their own colors. Normal styling returns automatically on recovery.

<details><summary>Preview the Down state</summary>

![Terminal Down state with red outlines and text, sample data](terminal-down.png)

</details>

When the validator reports a block proposal selection, gold stars travel across the terminal. An active sync committee duty gets a slower turquoise animation. Lights follow the Duty history card on the large dashboard while the banner remains visible on compact pages. A future committee assignment alone does not trigger the animation. Press **A** to pause or resume motion without hiding the announcement. These effects use the normal terminal refresh loop and make no extra requests.

Press **D** to switch between the dashboard and details. Smaller windows and multiple validator clients use the compact view to keep individual readings visible.

The client combines overview and validator details side by side when they fit, stacks them in a tall terminal, and uses extra pages only as needed. These previews use sample data. Press **P** to show or hide personal details. Colors depend on your terminal theme.

![Wide terminal showing the overview and validator side by side](terminal-wide.png)

In a smaller 68-column by 17-row window, the same readings span two screens.

![Terminal overview with a reboot notice, running containers, peers and disk forecast](terminal-overview.png)

Press **Space** to cycle to the validator details.

![Validator terminal page showing votes, estimated voting yield, missed attestations and block history](terminal-validator.png)

Press **Enter** at **Install the validatorwatch command for this user? [Y/n]**. On your next SSH login, run this from any directory.

```bash
validatorwatch
```

The shortcut links to the checkout from `~/.local/bin` and requires no sudo. If that directory is missing from PATH, the installer lists the shell startup files it will update before asking. It supports Bash login and interactive shells, Zsh and common POSIX login shells. Choosing **No** keeps existing settings. Unattended installs can create the shortcut but leave startup files alone. An existing unrelated command is preserved.

To use the new shortcut immediately in the same Bash session when PATH was missing, run `export PATH="$PATH:$HOME/.local/bin" && validatorwatch`. You can always run `python3 ~/validatorwatch/watch.py` directly. No desktop or pip installation is needed.

Over SSH, log in normally and type `validatorwatch`. The dashboard uses the remote terminal’s rows and columns and adapts as you resize your SSH window. To launch directly from a client without first opening a shell, request a terminal and quote the remote path to prevent local expansion.

```bash
ssh -t user@validator-host '~/.local/bin/validatorwatch'
```

The terminal uses the running dashboard’s loopback API and the port from the checkout’s `.env`. Use `--port 8090` to override it. Each refresh takes a new reading about every ten seconds. The display wraps and paginates on resize. Overview comes first, followed by validator duties and earnings. Details are visible by default. Press **P** to toggle privacy or launch with `validatorwatch --private`.

| Key | Action |
| --- | --- |
| D | Toggle large dashboard and details when available |
| Right, Down, Space or Tab | Open details or show the next page |
| Left, Up or Shift+Tab | Previous page |
| p | Toggle addresses, balances and validator counts |
| r | Refresh |
| q, Escape or Ctrl+C | Quit |

Use `validatorwatch --once` for a plain ASCII snapshot. Piping the command also selects this mode. Snapshots also show personal details by default. Use `validatorwatch --once --private` before sharing output. Terminal monitoring is read-only. Use the web dashboard for operations.

## Advanced setup

### Basic monitoring without Docker access

**Recommended for security-conscious users who can accept fewer readings.** Use a dedicated, unprivileged Linux account with no sudo rights, Docker socket access, access to signing keys or access to privileged client sockets. Use a fresh checkout and a new virtual environment. This option needs Git, Python 3.12 and venv support. Skip `install.sh` and the host helper.

```bash
git clone https://github.com/hexglenn/validatorwatch ~/validatorwatch &&
cd ~/validatorwatch &&
python3.12 -m venv .venv &&
sed '/^docker==/d' requirements.txt > .venv/monitor-requirements.txt &&
.venv/bin/python -m pip install -r .venv/monitor-requirements.txt &&
BIND_ADDRESS=127.0.0.1 PORT=8090 WAN_STATE_PATH="$PWD/wan.json" .venv/bin/python -m app
```

Open `http://127.0.0.1:8090` locally or use [SSH forwarding](#local-or-ssh-access). Leave the process running. Press **Ctrl+C** to stop. To start again from the checkout, repeat the last line. This direct Python launch reads shell environment variables and does not load Compose’s `.env`.

- **Available** — CPU, memory, accessible disks, network readings, readable update and reboot indicators, and reachable local geth, Beacon and MEV-Boost HTTP checks.
- **Unavailable in this setup** — Docker status and logs, log-based validator counts and rewards, fee recipient discovery, persistent history and host actions. Unknown container cards and a missing Docker module message are expected. Keep the account outside the Docker group.
- **Terminal only** — From another session, run `python3 ~/validatorwatch/watch.py --private`. The viewer requires a running dashboard API. It needs no Docker access and does not change the backend’s privileges.

## Configuration

Settings live in `~/validatorwatch/.env`. The recommended local-only HTTP configuration for one validator is shown below. The installer and Compose default to loopback when no address is set.

```bash
CONTAINER_GETH=geth
CONTAINER_BEACON=beacon
CONTAINER_VALIDATOR=validator
CONTAINER_MEVBOOST=mev-boost
BIND_ADDRESS=127.0.0.1
PORT=8090
GETH_P2P_PORT=30303
BEACON_P2P_PORT=12000,13000
BEACON_API=http://127.0.0.1:3500
```

Change the `CONTAINER_*` lines if `docker ps` shows different names. `PORT` is the dashboard. If something else is already on 8090, pick another port, such as `8092`. Port 8091 is reserved for optional LAN HTTPS. `GETH_P2P_PORT` and `BEACON_P2P_PORT` are the peer ports you forward; the page names them on the chain cards. Use `12000,13000` when the beacon listens on both.

After you edit `.env`, run the update command below. Every other setting, including beacon and geth URLs, is listed in `.env.example` and in the [technical notes](docs/TECHNICAL.md).

## Validator activity

Use **Light** or **Dark** to switch themes. **Hide info** requests a redacted snapshot without the hostname, LAN addresses, public IP history, advertised IP, fee recipient addresses, balances, rewards, prices, attester counts, duty totals, DDNS or disk paths. APY stays visible. Show info restores filtered operational entries for all clients including Validator. Raw text, keys and addresses stay out of the log panel. Private cards retain their layout and show only the public target and its USD equivalent for fee recipients. The first observed submission date appears only with Show info. Matching counts display once (25), while mismatches show both values (25/26). Both preferences persist in this browser. Hide the browser address bar separately when sharing your screen. Anyone who can reach the dashboard can still request the regular API.

The scheduled count comes from Prysm’s latest epoch schedule. With one validator client the dashboard checks local Prysm metrics on port 8081. When the active and exiting counts match the schedule, it shows scheduled / reported keys and separates pending, deposited and unknown keys. A missing or inconsistent reading leaves only the scheduled count. Set `EXPECTED_VALIDATORS` in `.env` to override the denominator, including for multiple clients. Assigned duties alone cannot confirm that each validator signed.

The banner shows **Healthy**, **Notice**, **Warning**, **Down** or **Unknown**. A host reboot request produces a lime-green **Notice**. Cumulative source, target or head rates at or below 90% produce notices. A critical condition takes priority. The System card shows the Linux distribution detected from the host’s os-release file. The updates card uses the distribution name when available and falls back to **System updates**. Pending counts require a compatible update-notifier cache. A dash means no count was available.

**Net balance since launch** can fall when rewards are withdrawn. Daily voting rewards and APY use only attestation rewards minus penalties from complete recent epochs. These estimates exclude proposals, sync committees, execution fees and MEV. A dash means unavailable. See [calculation details](docs/TECHNICAL.md#pulsechain-readings).

USD values use a recent PLS quote from CoinGecko or a WPLS/USDC estimate from DEX Screener. The card shows the source and time. These are current conversions, including for the historical balance change. Set `PLS_USD=off` to disable public price requests.

## Fee recipients and network checks

**Fee recipients** shows progress toward 32,000,000 PLS for each distinct `--suggested-fee-recipient` in the beacon and validator Docker arguments. A shared address gets one progress bar. The balance comes from synced local geth on PulseChain mainnet. It includes all funds in the account. Withdrawals can go to a separate address, and validator-specific overrides may route fees elsewhere. Allow extra PLS for gas. The dashboard never initiates a deposit.

Each address gets an estimated time remaining and target date after one hour of balance readings. The estimate updates on every refresh as the sample grows. The estimate uses the change between the oldest retained balance and the current balance over up to 30 days. Transfers and irregular payouts can move the date significantly. A flat or falling balance has no projected date.

**Public IP** compares the current IPv4 with the beacon’s `--p2p-host-ip` or, if absent, the IPv4 records for `--p2p-host-dns`. A match on any record is enough. **Ignore this mismatch** clears just that warning in this browser. Choose **Restore IP warning** to undo it. A changed address or dashboard service restart resets the acknowledgement.

## Duty history and disk forecasts

**Disk activity** uses [Linux disk counters](https://docs.kernel.org/admin-guide/iostats.html) from the host. Read and write rates in MB/s combine whole drives, excluding partitions and stacked devices. RAID can write to multiple drives. The graph shows the percentage of time the busiest drive had I/O in progress. I/O wait is the host CPU time Linux attributes to waiting for I/O. Neither percentage measures how much throughput remains. The figures include all host workloads.

Rates appear after two samples. Missing counters show as unavailable. In the terminal, **R/W MB/s** lists reads first and writes second when space permits. Press **D** for details on the large dashboard. No additional privileges or persistent data are required.

Docker Compose enables background sampling even while the browser is closed. Open the dashboard to see brief celebrations for newly detected proposer selections and sync committee membership. Reduced motion settings are respected.

Cumulative inclusion uses completed epochs since validator launch, falling back to full 320-second intervals of container uptime if the epoch count is missing. Intermediate readings are Notices. Unknown sample size suppresses inclusion alerts.

| Completed epochs | Warning | Healthy |
| --- | --- | --- |
| 0–5 | Suppressed | Warming up |
| 6–21 | <75% | >85% |
| 22–66 | <90% | >95% |
| 67–269 | <96% | >98% |
| 270+ | <98% | ≥99% |

- **Last attestation** counts from the last successful submission logged by this client since launch. Its color follows recorded missed votes. The first 15 minutes suppress missed-vote alerts. Recovery runs through minute 30. See [the scaling formula](docs/TECHNICAL.md#attestation-timing).
- **Missed attestations** counts complete recorded epochs over 24 hours. Incomplete records and silence never count as misses.
- **Block proposals and sync committees** show blockchain counts for the current validator keys through the latest checked checkpoint. The 30-day, 365-day and overall counts become complete independently. “So far” marks partial results and “Updating” replaces an unverified zero. A dash means no blockchain count is available. Local submissions and failures are separate observations. Live membership shows who is active now. Stars follow observed selections until an outcome, slot progression or updated membership ends the indication. Polling can miss short duties.
- **First attestation observed** is the earliest dated submission found for this client, including prior launches. Rotation and container replacement can remove earlier evidence. This is not an activation date.

Startup checks up to 20,000 recent lines for a quick result. In the background, ValidatorWatch automatically streams all retained logs for each configured validator container on its first import. The importer processes one container at a time and paces itself to about 2 MiB/s and 10% of one CPU core, whichever is slower. This is about 9 minutes per GiB at full speed. Docker may use additional CPU and disk bandwidth to read or decompress logs. There is no total size or duration cutoff. Older proposals and the earliest observed submission may appear later. Each successful scan saves a checkpoint in the history volume. Later starts read from that checkpoint, and a replacement container gets its own scan.

**Duty history** and the terminal show the current startup scan for each client. The line count, MiB read and UTC range update during the scan. **Log scan complete** means the results have been saved. On later starts these numbers cover the incremental scan only. Hide info suppresses the counts and timestamp. Docker streams logs without a total size, so there is no reliable percentage or ETA.

Only dated observations and scan progress are saved by the importer. Duplicate proposals count once. Deleted or rotated logs and past committee gauges cannot be recovered from this scan.

See [collection and retention details](docs/TECHNICAL.md#local-observations).

## Finalized Beacon history

**Scheduled attesters** shows the earliest activation of your current keys and the first verified inclusion when available. Activation is when a key became eligible for duties. It can predate this computer or installation. Hide info removes both dates.

**Duty history** pairs local observations with finalized results in each card. Never add the two counts together. Expand **Log and Beacon scans** to see each checked range, any gaps, and when the next batch is due. A retry can mean the node lacks older data even while the live chain is synced.

**Upcoming PulseChain duties** counts down to the next scheduled attestation slot and shows the number of local keys due, using current and next epoch committees when available. For proposals and sync committees it shows the average interval, the chance of at least one selection in 24 hours and 7 days, and the next published assignment in UTC. These are baseline odds before the draw. When the node publishes a future assignment, the web card and terminal show a live countdown with the average underneath. The terminal dashboard also gives these timers priority over local observations, which remain in Details. The timers follow schedule changes and disappear at the start of the duty. An assignment can change if the chain reorganizes. A long gap does not increase the odds.

For one configured validator client, a separate loopback reader checks the synced Beacon node about once a minute. It reads the PulseChain slot duration, epoch length, sync period and committee size from the node. It counts unique attesters across a complete epoch and uses active local keys or a matching current Prysm schedule. Each draw assumes equal effective stake and independent selections. The calculation counts actual slot or committee boundaries in each window. Unequal stake and changing membership affect accuracy. The next sync period and current and next proposer epochs are checked when the client supports them. During a refresh, the last measured validator counts can supply estimates for up to 150 seconds. These estimates are labeled. Missing assignments do not rule out selection. Hide info removes the forecast.

The web dashboard and terminal details show local submissions and finalized chain counts separately. The scanner runs automatically in Compose for a single validator client with full public keys in Prysm metrics and a loopback Beacon HTTP API. It checks sync before each batch. The history scanner makes one request at a time. Only consecutive header reads can accelerate, up to 16 per second when sustained low latency and spare CPU, memory and disk capacity allow. Skipped slots require a later block and its parent to confirm the gap. Expand **Log and Beacon scans** to see the current header rate limit and batch count. The ETA uses measured progress including pauses. Set `BEACON_HISTORY=off` in .env to disable it.

- **Canonical blocks** counts finalized blocks by the currently configured keys. A submission in a log alone does not establish inclusion. Missed proposals require historical assignments and evidence of a skipped slot.
- **Sync memberships** counts distinct local validators in each period, once per key per period.
- **First attestation included** gives the time of the earliest finalized block found carrying a vote by any of these keys, starting at activation. It can differ from when the validator sent the vote.
- Check the range under each count. The 30-day, 365-day and overall counts include only the part actually checked. Private mode shows duration instead of personal dates. Older historical states and duties may be unavailable on a pruned node.

Each history card shows scan progress and the range checked. The ETA uses up to 15 minutes of measured speed, including pauses between batches. It appears after at least one minute and three completed units. The first inclusion search has no predictable end and shows its status instead.

Progress and matching duties persist in `/data/activity.sqlite3.beacon` in the existing named volume. Updates resume on restart. The first scan can take days or longer. Changing networks or the activated key set starts a separate history. See [scan details](docs/TECHNICAL.md#finalized-beacon-history).
### Optional public history

Run the installer again to change this setting. Both monitoring modes support it without extra privileges.

| Choice | PUBLIC_BEACON_HISTORY | What it does |
|---|---|---|
| N (fresh default) | off | Uses only your local node for Beacon history. |
| Y | accelerated | Retrieves missing sync committee and first attestation data and requests historical proposer schedules when local assignments are unavailable. |

If you previously chose limited public access (`fallback`), Enter preserves that setting. Select **Y** to enable proposal searches too.

The [PulseChain Beacon API](https://rpc-beacon.pulsechain.com/eth/v1/validator/duties/proposer/350000) sees your IP and requested slots and epochs. Those dates may reveal approximate activation time. Matching stays on your host. ValidatorWatch sends no validator keys, indices or logs. You trust the provider for historical coverage, committee data and attestation records. It has no role in signing or live duties.

A complete schedule can replace 32 individual header reads with one request plus local confirmation of matching slots. A missing assignment in a public schedule can affect totals. Incomplete schedules or outages fall back to local header scanning. A long history can still require hundreds of thousands of requests, spaced at least two seconds apart. Expand **Log and Beacon scans** to see which public data has been used, why a request paused and when it can retry. Slow proposal schedules can switch to faster local header reads for five minutes. Committee and attestation lookups continue independently unless the whole service is unavailable or rate limited. Disabling public access preserves previously saved history and progress.


## Install host updates

On an APT host, choose **2** in the installer to install or refresh host controls. **Install updates** appears before **Restart host** over configured LAN HTTPS or loopback. Confirm with the same host code. The systemd job runs `apt update` then `apt upgrade -y` as root. It fails on index download errors and keeps existing configuration files on conflict. New dependencies are allowed. Packages requiring removals stay back. A successful upgrade clears the status message. Linux’s reboot-required marker triggers a Notice and the host never reboots automatically from this action. Package scripts may restart Docker or other services and interrupt voting. Schedule maintenance accordingly. Start and reboot requests are blocked while updates run. Check `sudo journalctl -u validatorwatch-updates.service` for results if disconnected. Pending counts use the host cache and may lag.

## Start a stopped container

Use the [optional host setup](#optional-host-reboot) below. Review your containers before registering them. Repeat registration after replacing a container or adding MEV-Boost.

On the HTTPS or loopback dashboard, **Start** replaces the status badge on a registered exited container. It starts only that existing container. Running, paused, restarting or missing clients have no action. Enter the same host confirmation code for each attempt. Verify the resulting logs and health.

1. Start **geth** first. **Beacon** requires geth to be running.
2. **MEV-Boost** can start independently. Check it before signing if you rely on a builder.
3. **Validator** requires running dependencies and a fresh, synced, non-optimistic beacon on local REST port 3500. Confirm that the original slashing protection database is intact and that the keys are inactive everywhere else. If you cannot verify this, leave it stopped. A local check cannot detect every other signer. See [duplicate signing risks](https://docs.ethstaker.org/help/slashing-explained/).

## Optional host reboot

The helper targets Ubuntu and requires systemd, Docker Engine and the standard `validator`, `beacon` and `geth` names. The dashboard shows each container’s restart policy. Check that Docker starts on boot and all three policies are `always`. Confirm the host can boot unattended, any chain storage mounts automatically and SSH will be available after boot. You may miss duties during maintenance.

Run the installer interactively. Fresh installs offer two modes. Existing controls add a removal choice. Pressing Enter or running unattended selects standard monitoring without changing an existing helper or Docker restart policies.

```bash
cd ~/validatorwatch && git pull --ff-only && bash install.sh
```

1. Choose **2** to authorize host setup with sudo, set the Docker restart policy to `always` for geth, beacon and validator in that order, and register the current container IDs. This allows Docker to start the validator on boot. First verify that these keys cannot sign on another host. MEV-Boost keeps its existing restart policy.
2. Choose **Yes** for LAN HTTPS and select your host’s private IPv4 address with its subnet prefix. The installer prints the HTTPS address and certificate fingerprint. Reserve the IP on your router. Choosing **No** at the HTTPS prompt selects local/SSH-only controls. The installer restarts only the dashboard to load the new configuration.
3. At **Allow HTTPS from all private LAN subnets, including routed VLANs?**, press Enter for only the selected subnet or choose **Yes** for all private IPv4 networks. Keep the host address and prefix as displayed if they match the validator. Your router and firewall must already permit the connection. This option does not modify them.
4. Retrieve the reusable code privately on the host with `sudo cat /etc/validatorwatch/reboot.code`. Reinstallation preserves this code. Never enter your sudo password in the dashboard.

### Direct LAN access

Open `https://<validator-IP>:8091` from an allowed subnet. For example, a host at 192.168.1.20 would use `https://192.168.1.20:8091`. All-private mode accepts sources in `10.0.0.0/8`, `172.16.0.0/12` and `192.168.0.0/16`. This can include reachable guest, IoT and VPN networks. Keep the narrower scope unless needed and block untrusted clients at the firewall. If your admin computer is on another VLAN, allow only its source IP to reach 8091. The setting controls HTTPS only. The HTTP monitoring port has its own `BIND_ADDRESS` and firewall rules.

The installer generates a self-signed certificate. Before trusting it, compare its SHA-256 fingerprint in the browser with the value printed by the installer or run this on the trusted host.

```bash
sudo openssl x509 -in /etc/validatorwatch/lan.crt -noout -fingerprint -sha256 -enddate
```

Do not enter the code if the fingerprint differs. Use the SSH option if your browser cannot verify the certificate. Rerun setup after an IP change or near certificate expiry. Keep both ports off the public internet. Direct HTTP on port 8090 remains for monitoring. The dashboard data is visible to anyone who can reach it. Only actions require the code.

### Local or SSH access

Open `http://127.0.0.1:8090` on the host or run this on a remote computer and keep the terminal open.

```bash
ssh -N -L 127.0.0.1:18090:127.0.0.1:8090 user@validator-host
```

Visit [the forwarded dashboard](http://127.0.0.1:18090). On the updates card, choose **Restart host**, enter the code and confirm.

After upgrading an existing installation, run `sudo bash ops/enable-reboot.sh` from the project directory to refresh the host helper and register the current containers. This keeps the existing code and LAN configuration.

A confirmed reboot sets missing `always` policies and verifies all three before shutdown. It stops running clients in validator, beacon, geth order and skips exited clients. Docker will also try to start previously stopped clients at boot. Verify these keys are not signing elsewhere before confirming. It keeps containers and images intact. Reconnect after boot and verify container status, peers, sync and new attestations. Docker restarts clients independently and does not guarantee readiness or startup order. See the [recovery notes](docs/TECHNICAL.md#reboot-helper).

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

Compose alone skips helper setup. The installer offers [Start and reboot setup](#optional-host-reboot) again on each interactive run. Decline if nothing changed.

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
