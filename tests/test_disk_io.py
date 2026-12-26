from app.collectors import host
import watch


def test_host_disk_samples(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "_IO", {})
    proc, sysfs = tmp_path/"proc", tmp_path/"sys"
    proc.mkdir()
    for dev in ["sda", "nvme0n1", "loop0", "dm-0", "md0", "stack"]:
        (sysfs/"block"/dev/"slaves").mkdir(parents=True)
    (sysfs/"block"/"stack"/"slaves"/"sda").touch()

    def sample(at, n):
        (proc/"stat").write_text(f"cpu {100+n*90} 0 0 0 {n*10} 0 0 0 0 0")
        devices = ["sda", "nvme0n1", "sda1", "nvme0n1p1", "loop0", "dm-0", "md0", "stack"]
        (proc/"diskstats").write_text("".join(
            f"8 {i} {d} 0 0 {10000*n} 0 0 0 {20000*n} 0 0 {(i+1)*1000*n} 0\n"
            for i, d in enumerate(devices)))
        return host.disk_activity(proc, sysfs, at)

    assert sample(0, 0)["state"] == "sampling"
    result = sample(10, 1)
    assert result == dict(state="ready", read_mbps=1.02, write_mbps=2.05, busy=20, iowait=10)
    assert sample(11, 1) == result
    assert sample(20, 1)["busy"] == 0
    assert sample(30, 0)["state"] == "sampling"
    (proc/"diskstats").unlink()
    assert host.disk_activity(proc, sysfs, 40)["state"] == "unavailable"
    assert sample(50, 1)["state"] == "sampling"


def test_disk_terminal_sizing():
    data = dict(summary={}, containers=dict(containers=[dict(role="validator", title="Validator")]),
                host=dict(disk_io=dict(state="ready", read_mbps=12.5, write_mbps=2.1, busy=17, iowait=3)))
    for width, height in [(114, 34), (132, 41), (190, 54)]:
        cells = watch.dashboard_lines(data, width, height, 100)
        labels = [text for _, _, text, _ in cells]
        assert "Uptime" in labels
        assert ("12.5/2.1" in labels) == (height > 34)
        assert all(x+len(text) < width and y < height for y, x, text, _ in cells)
    overview = str(list(watch.sections(data, True)))
    assert "Disk read 12.5 MB/s" in overview and "CPU I/O wait 3%" in overview
