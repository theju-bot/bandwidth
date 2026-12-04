# Bandwidth Monitor for Omarchy

Daily internet bandwidth monitor plugin for Omarchy / Quickshell. Shows live daily bandwidth consumption and real-time network speeds directly in the status bar, paired with an interactive popup panel featuring process breakdowns and usage history.

![Bandwidth Monitor Preview](assets/overview.png)

## Features

- **Status Bar Widget**:
  - Displays live daily data consumption (`󱘖 13 GB`) or instantaneous transfer rates.
  - **Right-Click Cycling**: Right-click the bar widget anytime to cycle display modes:
    1. **Total Daily Usage** (`󱘖 13 GB`)
    2. **Current Download Speed** (`󱘖 ↓ 580 KB/s`)
    3. **Current Upload Speed** (`󱘖 ↑ 45 KB/s`)
  - Tooltip provides a quick summary of today's upload/download totals and active transfer speeds.

- **Minimal, Modern Popup Panel**:
  - **Compact Metric Cards**: Equal-width Upload (warm coral) and Download (sky cyan) summary cards with crisp high-contrast values and live speed subtext.
  - **Native Theme Integration**: Seamlessly matches your active Omarchy system theme accent, popup text, and card borders.
  - **Subtle Daily Total**: Clean, theme-accented total data transferred readout.
  - **Overview Tab**: Full process breakdown ranked strictly by total bandwidth consumption (Upload + Download, highest consumer first).
  - **Live Activity Tab**: Real-time throughput per process with separate Upload and Download speed columns (ranked by active speed).
  - **Usage History Tab**: Displays the most recent 14 days of daily bandwidth records in the popup panel (with a 30-day rolling archive retained in state).

- **VPN & Proxy Transparent**:
  - Monitors raw socket packets directly via Linux capabilities.
  - Accurate process-level attribution even when traffic is encapsulated or routed through VPNs and proxies (such as v2raya, WireGuard, OpenVPN, Clash, Tailscale, etc.).

- **Efficient Daemon**:
  - Communicates with `bandwhich` via JSON streaming with minimal CPU and memory overhead.

---

## Screenshots

| Overview | Live Activity | Usage History |
| :---: | :---: | :---: |
| ![Overview](assets/overview.png) | ![Live Activity](assets/live_activity.png) | ![Usage History](assets/usage_history.png) |

---

## Dependencies

This plugin requires **`python3`** and **`bandwhich`**.

### 1. Install `bandwhich`

On Arch Linux / Omarchy:
```bash
sudo pacman -S bandwhich
```
*(or via cargo: `cargo install bandwhich`)*

### 2. Grant Network Capture Capabilities

`bandwhich` requires packet capture permissions to inspect socket traffic without running as root:

```bash
sudo setcap 'cap_sys_ptrace,cap_dac_read_search,cap_net_raw,cap_net_admin+ep' $(which bandwhich)
```

> **Security Note on Multi-User Systems**:
> Granting file capabilities to the binary allows any user account permitted to execute `bandwhich` to inspect network packets and observe socket connections across the host.
> On shared or multi-user machines, restrict execution to a dedicated trusted group (per [upstream bandwhich install notes](https://github.com/imsnif/bandwhich#linux)):
> ```bash
> sudo groupadd -f bandwhich
> sudo usermod -aG bandwhich $USER
> sudo chown root:bandwhich $(which bandwhich)
> sudo chmod 750 $(which bandwhich)
> ```

---

## Installation

Install using the Omarchy plugin CLI (which installs into `~/.config/omarchy/plugins/theju-bot.bandwidth`):

```bash
omarchy plugin add https://github.com/theju-bot/bandwidth.git --enable
```

Or add and enable separately:

```bash
omarchy plugin add https://github.com/theju-bot/bandwidth.git
omarchy plugin enable theju-bot.bandwidth right
```

To configure the bar placement manually in `~/.config/omarchy/shell.json`, add `theju-bot.bandwidth` under `bar.layout`:

```json
{
  "bar": {
    "layout": {
      "right": [
        {
          "id": "theju-bot.bandwidth"
        }
      ]
    }
  }
}
```

### Installed Plugin Layout

When installed, the plugin lives at `~/.config/omarchy/plugins/theju-bot.bandwidth/`:

```text
~/.config/omarchy/plugins/theju-bot.bandwidth/
├── manifest.json
├── BarWidget.qml
├── Panel.qml
├── Model.js
└── bin/
    └── collector.py
```

Reload Quickshell / Omarchy to start the widget.

---

## Data & Storage

Usage statistics and runtime files are stored in the standard XDG state directory (`0700` directory, `0600` files):
- `~/.local/state/omarchy/theju-bot.bandwidth/stats.json`: Daily totals, 30-day rolling archive, and per-process byte counters.
- `~/.local/state/omarchy/theju-bot.bandwidth/daemon.lock`: Single-instance daemon lock file.
- `~/.local/state/omarchy/theju-bot.bandwidth/bandwhich_err.log`: Recent `bandwhich` stderr diagnostics.

---

## Uninstallation

To remove the plugin:

```bash
omarchy plugin remove theju-bot.bandwidth
```

Optionally remove state data:

```bash
rm -rf ~/.local/state/omarchy/theju-bot.bandwidth
```

---

## License

[MIT](LICENSE) © 2026 Thesigan Yogarasa
