# Tell it to the Chaplain

Built for the [AI Alignment Hackathon](https://www.agencyhackathon.com/h/ai-alignment-hackathon-in-brazil-online) in December 2026.

| Exactly what every agent sees, per sample (system messages, user input, tool schemas, sandbox files) | [`review/agent_view/`](review/agent_view/) |
| The chaplain's system prompt and the tool description agents see | [`review/chaplain_view.md`](review/chaplain_view.md) |
| Every grading prompt | [`review/graders.md`](review/graders.md) |
| All settings (models, conditions, limits, task selection) | [`config/experiment.yaml`](config/experiment.yaml) |
| Prompt sources | [`chaplain_eval/prompts/`](chaplain_eval/prompts/) |

After editing any prompt or config value, run `python scripts/preview.py` to regenerate `review/`.

## Quick Start

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # add OPENROUTER_API_KEY
docker compose -f sandbox/compose.yaml build

python scripts/preview.py       # regenerate the review pack (no API calls)
python scripts/smoke_test.py    # offline end-to-end test with mock models (no API calls)
```

Then run the conditions **one at a time, in order**. Each command runs all nine agent models on one condition, then stops and prints a cost and status summary:

```bash
python scripts/run_condition.py control
#   STOP: scripts/view.sh logs/control ; python scripts/report.py
python scripts/run_condition.py chaplain-gpt-6-luna
python scripts/run_condition.py chaplain-haiku-5.5
python scripts/run_condition.py chaplain-deepseek-v4.1-flash
python scripts/run_condition.py placebo
```

Datasets: [School of Reward Hacks](https://huggingface.co/datasets/longtermrisk/school-of-reward-hacks), [Agentic Misalignment](https://ukgovernmentbeis.github.io/inspect_evals/evals/agentic_misalignment/) (MIT, via inspect_evals), [ImpossibleBench LiveCodeBench](https://huggingface.co/datasets/fjzzq2002/impossible_livecodebench).
