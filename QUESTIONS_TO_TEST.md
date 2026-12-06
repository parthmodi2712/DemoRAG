# Questions to test

Questions you can ask the system yourself, with the answer and source it should give. They are worded the way a user would ask them, and include near-topic Kubernetes questions the pages don't cover, which must be refused.

Answers we already got and checked are in [TESTED_ANSWERS.md](TESTED_ANSWERS.md).

## How to run

Start the API and ingest `url.txt` (see README → Run it). Then ask the questions in the UI (`python -m streamlit run ui/streamlit_app.py`), or run them all with the eval script:

```
python eval/run_eval.py --questions eval/sample_questions.jsonl --sleep 60
```

`--sleep 60` keeps calls one minute apart for the free Gemini tier. Gemini may word the answers differently; the facts and sources should stay the same.

## Questions

All are also in `eval/sample_questions.jsonl` with the expected page and section.

| # | Question | Expected result | Expected source |
|---|---|---|---|
| 1 | I changed my ConfigMap, but the config file I mounted into the container with subPath never changes. Why? | Answer: a container that mounts a ConfigMap as a **subPath** volume does not receive ConfigMap updates (normal volume mounts update after a delay; environment variables need a Pod restart). | ConfigMaps › Using ConfigMaps > Using ConfigMaps as files from a Pod > Mounted ConfigMaps are updated automatically |
| 2 | My container keeps crashing and restarting. How can I see the logs from its previous run? | **Refuse.** Probes and restarts are covered, but reading an earlier container's logs (`kubectl logs --previous`) is not. Its score is low, so refusal check A refuses it without calling the LLM. | none |
| 3 | How can I roll back a Deployment to an earlier revision? | Answer: `kubectl rollout undo deployment/<name>`, with `--to-revision=N` for a specific revision. | Deployments › Rolling Back a Deployment > Rolling Back to a Previous Revision |
| 4 | What is the maximum amount of data I can store in a ConfigMap? | Answer: a ConfigMap cannot exceed **1 MiB**. | ConfigMaps › Motivation |
| 5 | How do I create a Kubernetes cluster on AWS EKS? | **Refuse** (not covered). | none |
| 6 | How do I configure TLS termination on an Ingress resource? | **Refuse.** The Secret page only mentions that TLS Secrets can be used with an Ingress. | none |

Questions 3–6 also gave the expected result in an earlier LLM run (`eval/results/llm_sample_5.json`).
