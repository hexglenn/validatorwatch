function dashboard() {
  // Keep Chart.js instances outside Alpine's reactive proxy. Proxying Chart.js
  // options causes recursive lookups when the second reading updates the chart.
  const charts = {};
  return {
    data: null,
    error: "",
    loading: false,
    countdown: 10,
    refreshSeconds: 10,
    updatedAt: null,
    tick: Date.now(),
    cpuHist: [],
    memHist: [],
    diskHist: [],
    labels: [],
    timer: null,

    hidden: false,
    light: false,
    requestId: 0,
    ignoredIP: "",
    celebration: "",

    setIgnore(id) {
      this.ignoredIP = id || "";
      try { localStorage.setItem("vw-ignore", this.ignoredIP); } catch {}
      this.refresh();
    },
    advertisedLine() {
      const ad = this.net().advertisement || {};
      const label = {unset:"No advertised IPv4 configured", unknown:"Public IP unavailable", unresolved:"Beacon DNS lookup unavailable",
        match:"Advertised IP matches", mismatch:ad.ignored ? "IP mismatch ignored" : "Advertised IP differs"};
      return (label[ad.state] || "Advertisement unavailable") + (ad.ip ? " · " + ad.ip : "");
    },
    sampleWindow(days) {
      return days < 1 ? (days * 24).toFixed(1) + " hours" : days?.toFixed(1) + " days";
    },
    attestationAge(at) {
      if (!Number.isFinite(at)) return "None observed";
      // Anchor to the snapshot clock so an SSH or LAN viewer's clock skew
      // cannot shift host log times. Tick independently of network requests.
      const server = Date.parse(this.data?.generated_at);
      const now = Number.isFinite(server) ? server + (this.tick - this.updatedAt) : this.tick;
      const seconds = Math.max(0, Math.floor(now / 1000 - at));
      return Math.floor(seconds / 60) + "m " + seconds % 60 + "s ago";
    },
    walletEta(wallet) {
      const e = wallet.eta;
      if (wallet.ready) return "Target reached";
      if (!e) return "Target date unavailable";
      if (e.state === "learning") return "Estimating after 1h of balance readings";
      if (e.state === "flat") return "No target date · balance is flat or falling";
      if (e.state === "distant") return "Over 100 years at current net growth";
      const left = e.days < 1 ? "under a day" : e.days === 1 ? "1 day" : Math.ceil(e.days) + " days";
      const date = new Date(e.at * 1000).toLocaleDateString(undefined,
        {month:"short", day:"numeric", year:"numeric"});
      return "Estimated " + date + " · " + left + " left";
    },
    forecastLine(f) {
      if (!f) return "Forecast unavailable";
      if (f.state === "learning") return "Forecast needs 24h of readings";
      if (f.state === "stable") return "No net disk growth";
      const days = f.days < 1 ? "<1 day" : f.days > 365 ? ">1 year" : Math.ceil(f.days) + " days";
      return "Full in ~" + days + " · " + f.per_day.toFixed(2) + " GiB/day";
    },
    since(event) {
      if (!event) return "None observed";
      const mins = Math.max(0, Math.floor((Date.now()/1000 - event.at)/60));
      return mins < 1 ? "Just now" : mins < 60 ? mins + "m ago" :
        mins < 1440 ? Math.floor(mins/60) + "h " + mins%60 + "m ago" : Math.floor(mins/1440) + "d ago";
    },
    hostSeconds() {
      const server = Date.parse(this.data?.generated_at);
      return Math.floor((Number.isFinite(server) ? server + this.tick - this.updatedAt : this.tick) / 1000);
    },
    nextVote(client) {
      const now = this.hostSeconds();
      return client.outlook?.attest?.slots?.find(s => s.at > now);
    },
    voteCountdown(client) {
      const vote = this.nextVote(client);
      if (!vote) return "—";
      return this.dutyCountdown(vote) || "—";
    },
    dutyCountdown(duty) {
      if (!Number.isFinite(duty?.at)) return "";
      const left = duty.at - this.hostSeconds();
      if (left <= 0) return "";
      const hours = Math.floor(left / 3600);
      const mins = Math.floor(left / 60) % 60;
      const prefix = hours ? hours + "h " + String(mins).padStart(2, "0") : mins;
      return prefix + "m " + String(left % 60).padStart(2, "0") + "s";
    },
    voteTime(client) {
      const vote = this.nextVote(client);
      if (!vote) return "Waiting for the next published slot";
      return "Next slot starts at " + new Date(vote.at*1000).toISOString().slice(11,19) + " UTC";
    },
    beaconLine(kind) {
      const v = this.verified(), p = v.progress?.[kind], section = v[kind];
      if (!p) return "";
      const parts = [{blocks:"Beacon blocks", sync:"Beacon committees", vote:"First inclusion"}[kind]];
      if (section) parts.push(this.coverage(section));
      if (kind === "blocks" && v.reader) parts.push(v.reader);
      if (!this.hidden && p.done != null && p.total > 0 && p.state !== "complete")
        parts.push(p.done.toLocaleString() + (kind === "blocks" ? " epochs checked" : " periods checked"));
      if (section?.gaps) parts.push("Older results included · gaps remain");
      if (kind === "vote" && !this.hidden && v.vote_through) parts.push("Checked through " + this.chainDate(v.vote_through));
      if (v.errors?.[kind]) parts.push(v.errors[kind]);
      else parts.push(p.label);
      if (v.deferred?.[kind]) {
        const minutes = Math.ceil((v.deferred[kind] - this.hostSeconds()) / 60);
        parts.push(minutes > 0 ? "Cooling down · retry in ~" + minutes + " min" : "Retry next batch");
      } else if (v.retry_at && p.state !== "complete") {
        const left = v.retry_at - this.hostSeconds();
        parts.push(left > 0 ? "Next check in " + left + "s" : "Checking Beacon…");
      } else if (p.state === "retry") parts.push("Retry next batch");
      return parts.join(" · ");
    },
    // A zero is definitive only for a fully covered range. Never add
    // local observations to chain counts, even during a backfill.
    dutyCount(kind, index) {
      const row = this.verified()[kind];
      const count = row?.[kind === "blocks" ? "block" : "committee"]?.[index];
      if (count == null) return "—";
      if (!row.covered?.[index] && count === 0) return "Updating";
      if (index === 0) {
        const noun = kind === "blocks" ? "block" : "membership";
        return count + " " + noun + (count === 1 ? "" : "s") + (row.covered?.[0] ? "" : " so far");
      }
      return count + (index === 1 ? " in 365 days" : " total") + (row.covered?.[index] ? "" : " (Updating)");
    },
    confirmed(kind) {
      return [1, 2].map(i => {
        const value = this.dutyCount(kind, i);
        return value === "Updating" ? (i === 1 ? "365 days" : "Total") + " (Updating)" : value;
      }).join(" · ");
    },
    verified() { return this.data?.containers?.verified || {}; },
    chainDate(stamp) {
      return stamp ? new Date(stamp * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC" : "—";
    },
    coverage(section) {
      if (!section) return "Waiting for blockchain history";
      if (this.hidden) return section.days.toFixed(1) + " days checked";
      return this.chainDate(section.start) + " to " + this.chainDate(section.end) +
        (section.complete ? " · earliest eligible epoch reached" : " · partial history");
    },
    dutyName(event) {
      const labels = {chosen:"Proposer selected · epoch ", submitted:"Block submitted · slot ",
        failed:"Proposal failed · slot ", committee:"Sync committee · period "};
      return labels[event.kind] + event.index;
    },
    celebrate() {
      // Follow the latest observed duty state. No estimated duration or countdown.
      const clients = this.clients();
      const notices = [];
      if (clients.some(c => c.prysm?.selected)) notices.push("Block proposer selected!");
      if (clients.some(c => c.activity?.sync > 0)) notices.push("Sync committee duty active!");
      this.celebration = notices.join("  ★  ");
    },
    startRole: "",
    startMessage: "",
    startFor: "",
    canStart(card) {
      return this.localControl() && card.status === "exited" &&
        this.data?.start_targets?.includes(card.role) && card.id === card.role;
    },
    openStart(card) {
      if (!this.canStart(card) || this.rebootBusy) return;
      this.startRole = card.role;
      this.$refs.startDialog.showModal();
    },
    async startClient() {
      const role = this.startRole;
      const card = this.containerCards().find(c => c.id === role);
      if (this.rebootBusy || !card || !this.canStart(card)) {
        this.$refs.startDialog.close();
        return;
      }
      const headers = {"X-ValidatorWatch-Action": "confirm-start-" + role};
      if (role === "validator") {
        if (!this.$refs.exclusive.checked) return;
        headers["X-ValidatorWatch-Keys"] = "exclusive";
      }
      const code = this.$refs.startCode.value;
      this.$refs.startCode.value = "";
      this.$refs.startDialog.close();
      this.rebootBusy = true;
      this.startFor = role;
      this.startMessage = "Checking host and container…";
      try {
        const response = await fetch("/api/start/" + role, {
          method: "POST", redirect: "error", cache: "no-store", headers, body: code
        });
        const result = await response.json();
        this.startMessage = response.ok ? "Start confirmed. Verify logs and sync." :
          result.detail || "Check the host journal.";
      } catch {
        this.startMessage = "Result unknown. Check the host before retrying.";
      } finally {
        this.rebootBusy = false;
        this.refresh();
      }
    },
    rebootBusy: false,
    rebootMessage: "",

    localControl() {
      return (location.hostname === "127.0.0.1" && location.protocol === "http:") ||
        (location.protocol === "https:" && location.port === "8091");
    },
    async installUpdates() {
      if (this.rebootBusy || !this.localControl() || !this.data?.update_status) return;
      const code = this.$refs.updateCode.value;
      this.$refs.updateCode.value = "";
      this.$refs.updateDialog.close();
      this.rebootBusy = true;
      this.rebootMessage = "Requesting updates…";
      try {
        const response = await fetch("/api/updates", {
          method: "POST", redirect: "error", cache: "no-store",
          headers: {"X-ValidatorWatch-Action":"confirm-updates"}, body: code
        });
        const result = await response.json();
        this.rebootMessage = response.ok && result.status === "queued" ?
          "Updates queued." : result.detail || "Check the host journal.";
      } catch {
        this.rebootMessage = "Connection lost. Check the update service before retrying.";
      } finally {
        this.rebootBusy = false;
        this.refresh();
      }
    },
    async restartHost() {
      if (this.rebootBusy || !this.localControl() || !this.data?.reboot_enabled) return;
      const code = this.$refs.rebootCode.value;
      this.$refs.rebootCode.value = "";
      this.$refs.rebootDialog.close();
      this.rebootBusy = true;
      this.rebootMessage = "Checking Docker and client restart policies…";
      try {
        const response = await fetch("/api/reboot", {
          method: "POST", redirect: "error", cache: "no-store",
          headers: {"X-ValidatorWatch-Action":"confirm-reboot"}, body: code
        });
        const result = await response.json();
        if (response.status === 202 && result.status === "accepted") {
          this.rebootMessage = "Shutdown accepted. Reconnect after reboot and verify all clients.";
          return;
        }
        this.rebootMessage = result.detail || "Check the host journal before retrying.";
        this.rebootBusy = false;
      } catch {
        this.rebootMessage = "Connection lost. Verify the host before trying again.";
      }
    },

    panelOrder: ["activity", "history", "fees", "host", "containers", "chain"],
    neighbor(key, step) {
      const shown = this.panelOrder.filter(k => !(k === "history" && !this.clients().length));
      return shown[shown.indexOf(key) + step];
    },
    movePanel(key, step, button) {
      const other = this.neighbor(key, step);
      if (!other) return;
      // Swap visible neighbors, preserving the place of any privacy-hidden panel.
      this.panelOrder = this.panelOrder.map(k => k === key ? other : k === other ? key : k);
      try { localStorage.setItem("vw-panels", JSON.stringify(this.panelOrder)); } catch {}
      this.$nextTick(() => button.closest(".panel-heading")?.scrollIntoView({block:"nearest"}));
    },
    start() {
      try {
        const saved = JSON.parse(localStorage.getItem("vw-panels"));
        if (Array.isArray(saved) && saved.length === this.panelOrder.length &&
            this.panelOrder.every(k => saved.includes(k))) this.panelOrder = saved;
      } catch {}
      try {
        this.ignoredIP = localStorage.getItem("vw-ignore") || "";
        this.hidden = localStorage.getItem("vw-private") === "1";
        this.light = localStorage.getItem("vw-light") === "1";
      } catch { /* Private browsing can disable storage. */ }
      this.refresh();
      this.timer = setInterval(() => {
        this.tick = Date.now();
        if (this.loading) return;
        this.countdown -= 1;
        if (this.countdown <= 0) this.refresh();
      }, 1000);
      document.addEventListener("visibilitychange", () => {
        if (!document.hidden) this.refresh();
      });
    },

    preference(key, on) {
      try { localStorage.setItem("vw-" + key, on ? "1" : "0"); } catch {}
    },

    togglePrivacy() {
      this.hidden = !this.hidden;
      this.preference("private", this.hidden);
      // Remove the old snapshot immediately, even if the next poll fails.
      this.celebration = "";
      this.data = null;
      this.loading = false;
      this.refresh();
    },

    fleet() { return this.data?.containers?.fleet || {}; },
    accountLine() {
      const a = this.fleet().accounts;
      if (!a?.total) return "";
      const other = a.total - a.assigned - a.pending - a.deposited - a.unknown;
      return [a.pending + " pending", a.deposited + " deposited", a.unknown + " unknown",
              other ? other + " other" : ""].filter(Boolean).join(" · ");
    },
    rewardWindow(metrics) {
      const n = metrics?.sample_epochs;
      if (!n) return "Waiting for a complete set of voting records";
      return "Last " + n + (n === 1 ? " epoch" : " epochs") +
        " · " + Math.round(n * 320 / 60) + " min" + (n < 12 ? " · short sample" : "");
    },
    clients() { return this.containerCards().filter(c => c.role === "validator"); },
    countLevel() {
      const {count, expected} = this.fleet();
      if (count == null) return "unknown";
      return count === 0 || count < expected ? "warn" : "ok";
    },
    usd(n, unit) {
      const price = this.net().price?.usd;
      if (unit === "%" || !Number.isFinite(n) || !price) return "";
      const value = n * price;
      return "≈ " + value.toLocaleString("en-US", {style:"currency", currency:"USD",
        maximumFractionDigits: Math.abs(value) < 0.01 ? 6 : 2}) + (unit.endsWith("/d") ? "/d" : "");
    },
    quoteLine() {
      const q = this.net().price;
      if (!q?.usd) return "USD quote unavailable";
      return "1 PLS ≈ $" + q.usd.toPrecision(5) + " · " + q.source + " · " +
        new Date(q.at * 1000).toISOString().slice(11,16) + " UTC";
    },
    amount(n, unit) {
      if (!Number.isFinite(n)) return "—";
      return n.toLocaleString(undefined, {maximumFractionDigits: unit === "%" ? 2 : 4}) + unit;
    },

    async refresh() {
      if (this.loading) return;
      const id = ++this.requestId;
      this.loading = true;
      this.countdown = this.refreshSeconds;
      const ctrl = new AbortController();
      const killer = setTimeout(() => ctrl.abort(), 12000);
      try {
        const url = new URL("/api/status", location.origin);
        if (this.hidden) url.searchParams.set("private", "true");
        if (this.ignoredIP) url.searchParams.set("ignore", this.ignoredIP);
        const res = await fetch(url, { signal: ctrl.signal, cache: "no-store" });
        if (!res.ok) throw new Error("HTTP " + res.status);
        const snapshot = await res.json();
        if (id !== this.requestId) return;
        if (this.startMessage.startsWith("Start confirmed") &&
            !snapshot.containers?.containers?.some(c => c.id === this.startFor && c.status === "running")) {
          this.startMessage = "Container no longer running. Check its logs.";
        }
        if (this.rebootMessage === "Updates queued." && snapshot.update_status !== "idle")
          this.rebootMessage = "";
        this.data = snapshot;
        this.celebrate();
        this.error = "";
        this.updatedAt = this.tick = Date.now();
        this.refreshSeconds = this.data.refresh_seconds || 10;
        this.countdown = this.refreshSeconds;
        this.pushHistory();
        const title = this.data.summary && this.data.summary.title;
        document.title = "ValidatorWatch · " + (title || "Status");
      } catch (err) {
        if (id !== this.requestId) return;
        this.celebration = "";
        this.error = err && err.name === "AbortError"
          ? "The status request timed out. Showing the last reading."
          : "Could not refresh. Showing the last reading.";
        if (!this.data) this.error = "Could not reach /api/status on this machine.";
      } finally {
        clearTimeout(killer);
        if (id !== this.requestId) return;
        this.loading = false;
      }
    },

    summary() { return (this.data && this.data.summary) || { level: "unknown", title: "Starting", headline: "Waiting for the first reading", alerts: [], notes: [] }; },
    level() { return this.summary().level || "unknown"; },
    alerts() { return this.summary().alerts || []; },
    notes() { return this.summary().notes || []; },
    host() { return (this.data && this.data.host) || {}; },
    disks() { return this.host().disks || []; },
    net() { return (this.data && this.data.network) || {}; },
    wan() { return this.net().wan || {}; },
    ddns() { return this.net().ddns || {}; },
    checks() { return (this.net().internet && this.net().internet.checks) || []; },
    containerCards() { return (this.data && this.data.containers && this.data.containers.containers) || []; },
    chain() { return (this.data && this.data.chain) || {}; },

    levelClass(level) {
      if (level === "ok") return "level-ok";
      if (level === "notice") return "level-notice";
      if (level === "warn") return "level-warn";
      if (level === "crit") return "level-crit";
      return "level-unknown";
    },

    subtitle() {
      if (this.hidden) return "Privacy mode";
      const host = this.host();
      if (!this.data) return "Local validator host";
      const lan = (host.lan || []).map((item) => item.address).slice(0, 2).join(" · ");
      return [host.hostname, lan].filter(Boolean).join(" · ") || "Local validator host";
    },

    clockLine() {
      if (!this.updatedAt) return "Waiting for the first reading";
      const stamp = new Date(this.updatedAt).toLocaleTimeString();
      return stamp + " local · " + new Date(this.updatedAt).toISOString().slice(11,19) + " UTC · next " + Math.max(0, this.countdown) + "s";
    },

    pct(value) {
      if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
      return Number(value).toFixed(1) + "%";
    },

    rate(bps) {
      if (bps === null || bps === undefined || Number.isNaN(Number(bps))) return "measuring…";
      let value = Math.max(0, Number(bps));
      const units = ["B/s", "KB/s", "MB/s", "GB/s"];
      let index = 0;
      while (value >= 1024 && index < units.length - 1) {
        value /= 1024;
        index += 1;
      }
      const digits = value >= 10 || index === 0 ? 0 : 1;
      return value.toFixed(digits) + " " + units[index];
    },

    memLine() {
      const mem = this.host().memory || {};
      if (!mem.used_label) return "—";
      return mem.used_label + " of " + (mem.total_label || "—");
    },

    diskLevel() {
      const rows = this.disks().filter((disk) => disk.scope === "host");
      const ranks = { crit: 3, warn: 2, unknown: 1, ok: 0 };
      let best = "unknown";
      for (const disk of rows) {
        if ((ranks[disk.level] || 0) > (ranks[best] || 0)) best = disk.level;
      }
      return rows.length ? best : "unknown";
    },

    diskFree(disk) {
      if (disk.free_pct === null || disk.free_pct === undefined) return "—";
      return disk.free_pct + "% free";
    },

    diskRates() {
      const io = this.host().disk_io;
      if (io?.state === "sampling") return "Measuring disk activity…";
      if (io?.state !== "ready") return "Disk activity unavailable";
      return "Read " + io.read_mbps + " MB/s · Write " + io.write_mbps + " MB/s";
    },

    diskHint(disk) {
      if (!disk.free_label) return disk.label || "";
      return disk.free_label + " free · " + (disk.used_pct ?? "—") + "% used";
    },

    loadLine() {
      const load = this.host().load || {};
      if (load.m1 === null || load.m1 === undefined) return "—";
      const cpus = load.cpu_count ? " / " + load.cpu_count : "";
      return load.m1 + cpus;
    },

    wanLine() {
      if (this.hidden) return "Address and history hidden";
      const wan = this.wan();
      if (!wan.ip) return wan.error || "Lookup has not succeeded yet";
      const via = wan.source ? "via " + wan.source : "public address";
      return wan.stale ? via + " · last known" : via;
    },

    shortWhen(iso) {
      const when = new Date(iso);
      if (Number.isNaN(when.getTime())) return "";
      const sameDay = when.toDateString() === new Date().toDateString();
      if (sameDay) return when.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
      return when.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
    },

    wanHistory() {
      const wan = this.wan();
      if (!wan.ip || !wan.stable_since) return "";
      if (wan.previous && wan.changed_at) {
        const when = this.shortWhen(wan.changed_at);
        return when ? "Changed from " + wan.previous + " at " + when : "Changed from " + wan.previous;
      }
      const since = this.shortWhen(wan.stable_since);
      return since ? "Unchanged since " + since : "";
    },

    ddnsPill() {
      const ddns = this.ddns();
      if (!ddns.configured) return false;
      if (ddns.level === "ok" || ddns.level === "warn") return true;
      return Boolean(ddns.error);
    },

    ddnsText() {
      const ddns = this.ddns();
      const name = ddns.hostname || "DDNS";
      if (ddns.level === "ok") return name + " match";
      if (ddns.level === "warn") return name + " mismatch";
      return name + " DNS failed";
    },

    onlineWord() {
      const internet = this.net().internet || {};
      if (internet.online === true && internet.level === "ok") return "Online";
      if (internet.online === true) return "Degraded";
      if (internet.level === "crit") return "Offline";
      return "Unknown";
    },

    checkLevel(item) {
      if (!item.ok) return "crit";
      if ((item.latency_ms || 0) >= 500) return "warn";
      return "ok";
    },

    checkText(item) {
      if (!item.ok) return item.name + " down";
      return item.name + " " + item.latency_ms + " ms";
    },

    containerMeta(card) {
      const parts = [];
      if (card.restart_count !== null && card.restart_count !== undefined) {
        parts.push(card.restart_count + " restarts");
      }
      if (card.restart_policy) parts.push("Restart policy · " + card.restart_policy);
      if (card.error_lines) parts.push(card.error_lines + " error lines");
      if (card.warn_lines) parts.push(card.warn_lines + " warning lines");
      if (card.image) parts.push(card.image);
      return parts.join(" · ");
    },

    chainLevel(part) {
      const level = (part && part.level) || "unknown";
      if (part && part.inbound_warn && level === "ok") return "warn";
      return level;
    },

    peerLine(part) {
      if (!part || part.peers === null || part.peers === undefined) return "Peers: unknown";
      const inbound = part.peers_inbound;
      const outbound = part.peers_outbound;
      if (inbound === null || inbound === undefined || outbound === null || outbound === undefined) {
        return "Peers: " + part.peers;
      }
      return "Peers: " + part.peers + " (in: " + inbound + " / out: " + outbound + ")";
    },

    portLine(part) {
      const ports = (part && part.p2p_ports) || [];
      if (!ports.length) return "";
      return ports.length > 1 ? "P2P ports " + ports.join(" / ") : "P2P port " + ports[0];
    },

    word(part) {
      if (!part || part.configured === false) return "Off";
      if (part.level === "ok") return "OK";
      if (part.level === "warn") return "Check";
      if (part.level === "crit") return "Down";
      return "Unknown";
    },

    chainFigure(value, prefix) {
      if (value === null || value === undefined) return "—";
      return prefix + " " + value;
    },

    mevFigure() {
      const mev = this.chain().mev || {};
      if (mev.configured === false) return "Off";
      if (mev.status_code === 200 || mev.status_code === 204) return "OK";
      if (mev.status_code) return "HTTP " + mev.status_code;
      return "—";
    },

    versionLine() {
      const version = this.data && this.data.version;
      return version ? "ValidatorWatch " + version : "";
    },

    pushHistory() {
      const cpu = this.host().cpu ? this.host().cpu.percent : null;
      const mem = this.host().memory ? this.host().memory.percent : null;
      this.labels.push("");
      this.cpuHist.push(cpu === undefined ? null : cpu);
      this.diskHist.push(this.host().disk_io?.busy ?? null);
      this.memHist.push(mem === undefined ? null : mem);
      while (this.labels.length > 36) {
        this.labels.shift();
        this.cpuHist.shift();
        this.memHist.shift();
        this.diskHist.shift();
      }
      this.$nextTick(() => {
        this.draw("cpuChart", this.cpuHist, "#00b4ff");
        if (this.host().disk_io?.state === "ready") this.draw("diskChart", this.diskHist, "#00b4ff");
        this.draw("memChart", this.memHist, "#0080ff");
      });
    },

    draw(refName, values, color) {
      const canvas = this.$refs[refName];
      if (!canvas || !window.Chart) return;
      if (!charts[refName]) {
        charts[refName] = new window.Chart(canvas, {
          type: "line",
          data: {
            labels: this.labels.slice(),
            datasets: [{
              data: values.slice(),
              borderColor: color,
              backgroundColor: color + "33",
              fill: true,
              tension: 0.35,
              pointRadius: 0,
              borderWidth: 2,
              spanGaps: refName !== "diskChart",
            }],
          },
          options: {
            animation: false,
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false }, tooltip: { enabled: false } },
            scales: {
              x: { display: false },
              y: { display: false, min: 0, max: 100 },
            },
          },
        });
        return;
      }
      const chart = charts[refName];
      chart.data.labels = this.labels.slice();
      chart.data.datasets[0].data = values.slice();
      chart.update();
    },
  };
}

window.dashboard = dashboard;
