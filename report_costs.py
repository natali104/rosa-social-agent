"""Measured cost per resolved case, computed from the action journal.

    python report_costs.py [path/to/actions.jsonl ...] [--escalation-share 0.2] [--monthly-fixed 64]

Without --escalation-share the measured escalation rate from the journal is used.
Formula (from the assignment): model calls + escalation share × human cost + monthly costs / cases.
"""

from __future__ import annotations

import argparse
import glob
import json
from collections import defaultdict
from pathlib import Path

HUMAN_MINUTES, HOURLY_RATE, MONTHLY_CASES = 4, 11.0, 2500


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("journals", nargs="*", default=["logs/actions.jsonl"])
    parser.add_argument("--escalation-share", type=float)
    parser.add_argument("--monthly-fixed", type=float, default=64.0)
    parser.add_argument("--eur-per-usd", type=float, default=0.87)
    args = parser.parse_args()

    files = [f for pattern in args.journals for f in glob.glob(pattern)]
    if not files:
        print("No journal found. Run the agent or `python run_tests.py` first.")
        return 1

    conv = defaultdict(lambda: {"cost": 0.0, "calls": 0, "escalated": False, "channel": None})
    for f in files:
        for line in Path(f).read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            c = conv[(f, e["conversation_id"])]
            if e["event"] == "input_received":
                c["channel"] = e["data"]["channel"]
            elif e["event"] == "model_call":
                c["cost"] += e["data"]["cost_usd"]
                c["calls"] += 1
            elif e["event"] == "reply_ready":
                c["escalated"] = bool(e["data"]["summary"]["escalations"])

    customer = [c for c in conv.values() if c["channel"] and c["channel"] != "team"]
    if not customer:
        print("No customer conversations in the journal.")
        return 1
    n = len(customer)
    model_eur = sum(c["cost"] for c in customer) / n * args.eur_per_usd
    calls = sum(c["calls"] for c in customer) / n
    measured_share = sum(c["escalated"] for c in customer) / n
    share = args.escalation_share if args.escalation_share is not None else measured_share

    human = HUMAN_MINUTES / 60 * HOURLY_RATE
    fixed = args.monthly_fixed / MONTHLY_CASES
    agent = model_eur + share * human + fixed

    print(f"Journals: {len(files)} · customer messages: {n} · avg model calls/message: {calls:.2f}")
    print(f"Measured model cost/message:   €{model_eur:.4f}")
    print(f"Escalation share used:         {share:.0%} (measured in journal: {measured_share:.0%})")
    print("Note: test suites are escalation-heavy on purpose - use a realistic share for the business case.")
    print()
    print(f"Human:  {HUMAN_MINUTES}/60 × €{HOURLY_RATE:.2f} = €{human:.3f} per message")
    print(f"Agent:  €{model_eur:.3f} + {share:.0%} × €{human:.3f} + €{args.monthly_fixed:.0f}/{MONTHLY_CASES}"
          f" = €{agent:.3f} per message")
    print(f"Saving: {1 - agent / human:.0%} · monthly €{human * MONTHLY_CASES:,.0f} → €{agent * MONTHLY_CASES:,.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
