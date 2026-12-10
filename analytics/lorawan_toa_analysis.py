"""LoRaWAN Time on Air (ToA), Class A Latency, and Battery Life Analysis.

Implements the equations from Semtech Application Note AN1200.22 (LoRa Modulation Basics),
assuming a 13-byte LoRaWAN MAC overhead, BW = 125 kHz, and CR = 4/5.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Dict

import matplotlib.pyplot as plt
import numpy as np

# Standard PHY/MAC parameters (Semtech AN1200.22 + LoRaWAN 1.0.4)
BW_HZ = 125_000            # Bandwidth (Hz)
CR = 1                     # Coding Rate 4/(4 + CR) -> 1 corresponds to 4/5
N_PREAMBLE = 8             # Standard LoRaWAN preamble symbols
CRC_ENABLED = 1            # Uplink payload CRC enabled
IMPLICIT_HEADER = 0        # Explicit header mode (IH = 0)
MAC_HEADER_BYTES = 13      # Minimum LoRaWAN MAC overhead (MHDR + FHDR + FPort + MIC)
RX1_DELAY_S = 1.0          # Default Class A RX1 window delay (seconds)

# Battery lifetime estimation parameters (typical 2400 mAh LiSOCl2 cell)
BATTERY_MAH = 2400.0
TX_CURRENT_MA = 80.0       # Typical TX draw (~+14 to +20 dBm)
RX_CURRENT_MA = 12.0       # Typical RX1/RX2 listening draw
SLEEP_CURRENT_MA = 0.005   # Deep sleep (~5 uA)
RX_WINDOW_S = 0.25         # Average active RX/processing time per cycle
UPLINKS_PER_DAY = 24.0     # 1 uplink per hour
BATTERY_USABLE_FRAC = 0.85 # Practical derating (85% of nominal capacity)

OUTPUT_DIR = Path(__file__).resolve().parent / "output"


def compute_lora_timing(
    sf: int,
    app_payload_bytes: int,
    bw_hz: int = BW_HZ,
    cr: int = CR,
    n_preamble: int = N_PREAMBLE,
    crc: int = CRC_ENABLED,
    ih: int = IMPLICIT_HEADER,
) -> Dict[str, float]:
    """Compute LoRa timing metrics according to Semtech AN1200.22."""
    pl_total = app_payload_bytes + MAC_HEADER_BYTES
    t_sym_s = (2 ** sf) / bw_hz
    t_preamble_s = (n_preamble + 4.25) * t_sym_s

    # Low Data Rate Optimize (DE=1) is mandatory when T_sym >= 16 ms (SF11/SF12 @ 125 kHz)
    de = 1 if t_sym_s >= 0.016 else 0

    numerator = 8 * pl_total - 4 * sf + 28 + 16 * crc - 20 * ih
    denominator = 4 * (sf - 2 * de)
    n_payload = 8 + max(math.ceil(numerator / denominator) * (cr + 4), 0)

    t_payload_s = n_payload * t_sym_s
    toa_s = t_preamble_s + t_payload_s
    bitrate_bps = sf * (bw_hz / (2 ** sf)) * (4.0 / (4.0 + cr))

    return {
        "sf": sf,
        "app_bytes": app_payload_bytes,
        "total_bytes": pl_total,
        "t_sym_ms": t_sym_s * 1000.0,
        "t_preamble_ms": t_preamble_s * 1000.0,
        "t_payload_ms": t_payload_s * 1000.0,
        "toa_ms": toa_s * 1000.0,
        "toa_s": toa_s,
        "bitrate_bps": bitrate_bps,
        "de": de,
    }


def estimate_battery_years(toa_s: float) -> float:
    """Estimate battery lifetime in years for 1 Class A uplink/hour."""
    tx_mah_per_msg = TX_CURRENT_MA * (toa_s / 3600.0)
    rx_mah_per_msg = RX_CURRENT_MA * (RX_WINDOW_S / 3600.0)
    active_s_per_day = UPLINKS_PER_DAY * (toa_s + RX_WINDOW_S)
    sleep_h_per_day = max(24.0 - active_s_per_day / 3600.0, 0.0)
    sleep_mah_per_day = SLEEP_CURRENT_MA * sleep_h_per_day

    daily_mah = UPLINKS_PER_DAY * (tx_mah_per_msg + rx_mah_per_msg) + sleep_mah_per_day
    usable_mah = BATTERY_MAH * BATTERY_USABLE_FRAC
    return (usable_mah / daily_mah) / 365.25


def plot_toa_vs_sf(sfs: list[int], payloads: list[int], out_path: Path) -> None:
    """Generate Chart 1: Time on Air (ms) vs Spreading Factor for different payloads."""
    plt.rcParams.update({"font.size": 10, "font.family": "sans-serif"})
    fig, ax = plt.subplots(figsize=(8.2, 4.8))

    colors = ["#0077B6", "#D97706", "#B91C1C"]
    markers = ["o", "s", "^"]

    for payload, color, marker in zip(payloads, colors, markers):
        toas = [compute_lora_timing(sf, payload)["toa_ms"] for sf in sfs]
        ax.plot(
            sfs,
            toas,
            marker=marker,
            lw=2.2,
            color=color,
            label=f"{payload} B app ({payload + MAC_HEADER_BYTES} B total)",
        )
        for sf, val in zip(sfs, toas):
            offset_y = 65 if payload == 50 else (-95 if payload == 10 and sf >= 11 else 45)
            if sf >= 10 or payload == 50:
                ax.annotate(
                    f"{val:.0f} ms",
                    (sf, val),
                    textcoords="offset points",
                    xytext=(0, 8 if offset_y > 0 else -13),
                    ha="center",
                    fontsize=8,
                    color=color,
                    fontweight="bold",
                )

    ax.axhline(
        400.0,
        color="#15803D",
        ls="--",
        lw=1.5,
        label="Typical AU915 Dwell Time limit (400 ms)",
    )
    ax.set_title("Time on Air (ToA) vs. Spreading Factor (BW = 125 kHz, CR = 4/5)")
    ax.set_xlabel("Spreading Factor (SF)")
    ax.set_ylabel("Time on Air (ms)")
    ax.set_xticks(sfs)
    ax.set_xticklabels([f"SF{sf}" for sf in sfs])
    ax.set_ylim(0, 3150)
    ax.grid(True, ls="--", alpha=0.4)
    ax.legend(loc="upper left", frameon=True)
    plt.tight_layout()
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def plot_class_a_latency(sfs: list[int], out_path: Path) -> None:
    """Generate Chart 2: Total Class A round-trip latency (Uplink + RX1_DELAY + Downlink)."""
    app_up_bytes = 25
    app_down_bytes = 10

    up_s = np.array([compute_lora_timing(sf, app_up_bytes)["toa_s"] for sf in sfs])
    rx1_s = np.full(len(sfs), RX1_DELAY_S)
    down_s = np.array([compute_lora_timing(sf, app_down_bytes)["toa_s"] for sf in sfs])
    total_s = up_s + rx1_s + down_s

    fig, ax = plt.subplots(figsize=(8.2, 4.8))
    x = np.arange(len(sfs))
    width = 0.56

    ax.bar(x, up_s, width, label=f"Uplink ToA ({app_up_bytes} B app)", color="#0077B6")
    ax.bar(x, rx1_s, width, bottom=up_s, label="Default RX1_DELAY (1.0 s)", color="#CBD5E1", edgecolor="#64748B")
    ax.bar(
        x,
        down_s,
        width,
        bottom=up_s + rx1_s,
        label=f"Downlink ToA ({app_down_bytes} B app)",
        color="#D97706",
    )

    for xi, tot in zip(x, total_s):
        ax.text(xi, tot + 0.09, f"{tot:.2f} s", ha="center", va="bottom", fontsize=9, fontweight="bold")

    ax.axhline(0.1, color="#B91C1C", ls=":", lw=1.6, label="Hard real-time target (< 0.1 s)")
    ax.set_title("Minimum Bidirectional Latency in Class A (Semtech AN1200.22)")
    ax.set_xlabel("Spreading Factor (SF)")
    ax.set_ylabel("Total Response Latency (s)")
    ax.set_xticks(x)
    ax.set_xticklabels([f"SF{sf}" for sf in sfs])
    ax.set_ylim(0, max(total_s) * 1.15)
    ax.grid(True, axis="y", ls="--", alpha=0.4)
    ax.legend(loc="upper left", frameon=True, fontsize=8.5)
    plt.tight_layout()
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def plot_battery_and_bitrate(sfs: list[int], out_path: Path) -> None:
    """Generate Chart 3: Estimated battery autonomy and raw LoRa bitrate."""
    app_bytes = 25
    timings = [compute_lora_timing(sf, app_bytes) for sf in sfs]
    bitrates_kbps = [t["bitrate_bps"] / 1000.0 for t in timings]
    battery_years = [estimate_battery_years(t["toa_s"]) for t in timings]

    fig, ax1 = plt.subplots(figsize=(8.2, 4.6))
    x = np.arange(len(sfs))

    bars = ax1.bar(x, battery_years, width=0.52, color="#15803D", alpha=0.82, label="Estimated autonomy (years)")
    ax1.set_ylabel("Estimated Battery Life (years)", color="#15803D")
    ax1.tick_params(axis="y", labelcolor="#15803D")
    ax1.set_xticks(x)
    ax1.set_xticklabels([f"SF{sf}" for sf in sfs])
    ax1.set_xlabel("Spreading Factor (SF)")
    ax1.set_ylim(0, max(battery_years) * 1.18)
    ax1.grid(True, axis="y", ls="--", alpha=0.35)

    for bar, yrs in zip(bars, battery_years):
        ax1.text(
            bar.get_x() + bar.get_width() / 2.0,
            yrs + 0.25,
            f"{yrs:.1f} y",
            ha="center",
            va="bottom",
            fontsize=8.5,
            color="#15803D",
            fontweight="bold",
        )

    ax2 = ax1.twinx()
    ax2.plot(x, bitrates_kbps, color="#0F2942", marker="o", lw=2.2, label="Raw data rate (kbps)")
    ax2.set_ylabel("LoRa Bitrate (kbps)", color="#0F2942")
    ax2.tick_params(axis="y", labelcolor="#0F2942")

    ax1.set_title("Impact of SF on Battery Life (2400 mAh, 1 pkt/h, 25 B) and Bitrate")

    handles1, labels1 = ax1.get_legend_handles_labels()
    handles2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(handles1 + handles2, labels1 + labels2, loc="upper right", frameon=True, fontsize=8.5)

    plt.tight_layout()
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def export_summary_csv(sfs: list[int], payloads: list[int], csv_path: Path) -> None:
    """Export consolidated metrics to CSV and print summary table to stdout."""
    rows = []
    print("\n=== Semtech AN1200.22 Summary (BW = 125 kHz, CR = 4/5, +13 B MAC) ===")
    print(f"{'SF':<5} {'App(B)':<7} {'ToA(ms)':<10} {'Bitrate(bps)':<14} {'RX1 Lat(s)':<12} {'Battery(yrs)'}")
    print("-" * 68)
    for payload in payloads:
        for sf in sfs:
            t = compute_lora_timing(sf, payload)
            down = compute_lora_timing(sf, 10)
            lat_s = t["toa_s"] + RX1_DELAY_S + down["toa_s"]
            bat_yrs = estimate_battery_years(t["toa_s"])
            rows.append(
                {
                    "sf": f"SF{sf}",
                    "app_payload_bytes": payload,
                    "mac_total_bytes": int(t["total_bytes"]),
                    "t_sym_ms": round(t["t_sym_ms"], 2),
                    "toa_ms": round(t["toa_ms"], 2),
                    "bitrate_bps": round(t["bitrate_bps"], 1),
                    "class_a_roundtrip_s": round(lat_s, 3),
                    "battery_years_1msg_h": round(bat_yrs, 2),
                }
            )
            print(
                f"SF{sf:<3} {payload:<7} {t['toa_ms']:<10.2f} "
                f"{t['bitrate_bps']:<14.1f} {lat_s:<12.3f} {bat_yrs:.2f}"
            )

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    sfs = [7, 8, 9, 10, 11, 12]
    payloads = [10, 25, 50]

    toa_img = OUTPUT_DIR / "toa_vs_sf.png"
    lat_img = OUTPUT_DIR / "class_a_latency.png"
    bat_img = OUTPUT_DIR / "battery_and_bitrate.png"
    csv_out = OUTPUT_DIR / "toa_summary.csv"

    plot_toa_vs_sf(sfs, payloads, toa_img)
    plot_class_a_latency(sfs, lat_img)
    plot_battery_and_bitrate(sfs, bat_img)
    export_summary_csv(sfs, payloads, csv_out)

    print(f"\nFiles saved to: {OUTPUT_DIR}")
    for path in (toa_img, lat_img, bat_img, csv_out):
        print(f" - {path.name}")


if __name__ == "__main__":
    main()
