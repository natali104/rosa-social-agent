# Cost of one resolved case – agent vs. human

All figures in EUR. Case numbers: **2,500 messages/month**, **4 min of human work per message**, **€11/hour**.

## Human

```
minutes per case / 60 × hourly rate = 4 / 60 × 11 = €0.73 per message
2,500 × €0.73 = €1,833 per month
```

## Agent

Formula from the assignment:

```
model calls + escalation share × human cost + monthly costs / number of cases
```

### Assumptions (estimates – replace them with the measured values)

| Assumption | Value | Basis |
|---|---|---|
| Model | Claude Opus 5.5, effort `medium` | $4 / 1M input tokens, $20 / 1M output tokens, $0.20 / 1M cached input (list price, Nov 2026 – check the current prices) |
| Model calls per message | 2 | one tool round (catalog/policy) + the answer |
| Tokens per call | ~3,500 static (system + tools) + ~600 dynamic input, ~300 output (incl. thinking) | estimated from the prompt and tool-schema size (~7k characters + 5 tool schemas); replace with measured `usage` |
| Prompt cache | **not counted** (conservative) | messages arrive several minutes apart, so the 5-minute cache often expires; with cache hits the model cost drops by about 60% |
| USD → EUR | 0.87 | assumption |
| Escalation share | **20%** | skin reactions, complaints, specific orders, press; a person then spends the full 4 min |
| Monthly fixed costs | €64 | hosting/integration €20 + 4 h/month of human review of the journal and drafts (4 × €11) |

### Calculation

```
Model, per call:   3,500 × $4/M + 600 × $4/M + 300 × $20/M = $0.0224
Model, per message: 2 calls × $0.0224 = $0.045 ≈ €0.039

Escalations:  20% × €0.73 = €0.147
Fixed:        €64 / 2,500  = €0.026
------------------------------------------------
Agent:        €0.039 + €0.147 + €0.026 ≈ €0.21 per message
```

| | Per message | Per month (2,500) |
|---|---|---|
| Human | €0.73 | €1,833 |
| Agent (incl. escalations) | **€0.21** | **≈ €530** |
| Saving | **−71%** | **≈ €1,300 / month** |

On top of the money saved, the **first reply comes in under a minute instead of 9 hours** for the roughly 80% of messages the agent resolves itself.

### Sensitivity

| Escalation share | Agent cost / message | Saving vs. human |
|---|---|---|
| 10% | €0.14 | −80% |
| 20% (base) | €0.21 | −71% |
| 35% | €0.32 | −56% |
| 50% | €0.43 | −41% |

The model cost is small (about 5% of the agent's cost). **Escalations drive the economics**, so lowering unnecessary escalations matters more than picking a cheaper model. The agent breaks even with a person only at **about 91% escalations**. If quality holds, a cheaper model such as Claude Haiku 5.5 would cut the model share by roughly 40×, but it only changes the total by about €0.04.

Not included: the one-time build cost of integrating with the Meta Graph API, and the team's training (AI literacy, AI Act Art. 4).

## Note on the free prototype

The live tests in `docs/test_protocol.md` were run on **Google Gemini (`gemini-3-flash-preview`) on the free tier**, so the measured model cost of the prototype is **€0**. The business case above is calculated for **Claude Opus 5.5**, the intended production model. Even if the model cost were zero, the agent would cost ≈ €0.17 per message, because escalations and fixed costs dominate. The free tier is not suitable for production: it has low rate limits, no SLA, and its data terms differ.

## How to measure the real numbers

Every model call writes its token usage and cost to `logs/actions.jsonl`. After a test or pilot run:

```bash
python report_costs.py                      # uses logs/actions.jsonl
python report_costs.py results/run-*/logs/actions.jsonl --escalation-share 0.2 --monthly-fixed 64
```

The script reports the measured model cost per message and the escalation rate, then recomputes the comparison above.
