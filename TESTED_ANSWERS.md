# Tested questions and answers

Real answers from this system (Gemini 3.5 Flash-Lite, 2026-12-05), each checked against the source page. Each question is worded the way a user would ask it, not the way the docs phrase it. A near-topic Kubernetes question the pages don't cover is included, which the system must refuse.

Questions you can ask yourself are in [QUESTIONS_TO_TEST.md](QUESTIONS_TO_TEST.md).

## How to re-run

Start the API and ingest `url.txt` (see README → Run it). Then either:
- ask the questions in the UI (`python -m streamlit run ui/streamlit_app.py`), or
- run them all with the eval script:

```
# Kubernetes questions (index built from url.txt)
python eval/run_eval.py --questions eval/sample_questions.jsonl --sleep 60

# LangChain questions: first ingest https://docs.langchain.com/oss/python/langchain/messages
# (UI URL box, or POST /ingest {"urls": ["..."]}), then:
python eval/run_eval.py --questions eval/sample_questions_langchain.jsonl --sleep 60

# no LLM calls: only checks that retrieval finds the right page and section
python eval/run_eval.py --questions eval/sample_questions.jsonl --retrieval-only
```

`--sleep 60` keeps calls one minute apart for the free Gemini tier. Each question that gets past the score check (refusal check A) uses one LLM call. The files hold the expected page, section and answer for every question.

Gemini may word the answers differently on another run. The facts and sources should stay the same.
---

### Kubernetes (pages from `url.txt`)

#### 1. ✅ answered correctly
**Q:** Do I have to base64 encode my password myself for a Secret?

**A:**
> No, you do not have to base64 encode your password yourself. As an alternative to base64 encoding values in the data field, you can specify the stringData field, which accepts arbitrary strings (such as clear text content).
>
> **Sources**
> - Secrets › Working with Secrets > Creating a Secret > Constraints on Secret names and data
> - Secrets › Types of Secret > Basic authentication Secret

**Check:** correct. The page says: *"The values for all keys in the `data` field have to be base64-encoded strings. If the conversion to base64 string is not desirable, you can choose to specify the `stringData` field instead, which accepts arbitrary strings as values."* The Basic authentication section says the same thing ("you can alternatively provide the clear text content using the `stringData` field"). Both sources are the right sections. The question never says "stringData", so this tests different wording.

#### 2. ✅ answered correctly
**Q:** What happens if I scale up halfway through a rollout?

**A:**
> When you or an autoscaler scale a RollingUpdate Deployment that is in the middle of a rollout, the Deployment controller uses proportional scaling to balance the additional replicas across the existing active ReplicaSets to mitigate risk.
>
> Specifically:
> - Additional replicas are spread across all active ReplicaSets (ReplicaSets with Pods).
> - Bigger proportions are given to ReplicaSets with the most replicas, while lower proportions go to those with fewer replicas.
> - Any leftovers are added to the ReplicaSet with the most replicas.
> - ReplicaSets with zero replicas are not scaled up.
>
> **Sources**
> - Deployments › Scaling a Deployment > Proportional scaling

**Check:** correct and complete. All four rules match the page's "Proportional scaling" section. The page's worked example (10 → 15 replicas puts 3 in the old ReplicaSet and 2 in the new one) is not repeated, which is fine. The source is the exact section. The question doesn't use the term "proportional scaling", but the system found it.

#### 3. ✅ refused correctly (near-topic, not covered)
**Q:** How do I rotate the encryption key for Secrets in etcd?

**A:**
> REFUSED: I can't answer that from the indexed documentation. (reason: not_in_documentation)

**Check:** correct. The Secret page only says Secrets are stored unencrypted in etcd by default and recommends enabling encryption at rest. It doesn't explain key rotation. The top retrieved chunk scored above the threshold (it is about Secrets and etcd), so this question reached Gemini. Gemini refused it rather than writing an answer from general knowledge (refusal check B).

### LangChain (a page outside `url.txt`, added through the UI)

These show that the "add any URL" path works on a site with a different layout. Ingest the page first: https://docs.langchain.com/oss/python/langchain/messages

#### 4. ✅ answered correctly (fact from a table)
**Q:** What does a normalized finish reason of "length" mean, and where does an AIMessage store why the model stopped?

**A:**
> A normalized finish reason of length means that the output hit the token limit.
>
> An AIMessage records why the model stopped in its response_metadata under the keys finish_reason, normalized_finish_reason, and (for Anthropic only) finish_state.
>
> **Sources**
> - Messages › Message types > AI message > Finish reason

**Check:** correct. Both facts come from an HTML table on the page, which shows that tables survive cleaning in a form the model can read.

#### 5. ✅ answered correctly (answer with code)
**Q:** How do I send the result of a tool call back to the model?

**A:**
> To send the result of a tool call back to the model, you use ToolMessage objects to pass the results of a single tool execution back to the model. Here is a simple example of how to create and use a tool message:
>
> ```python
> from langchain.messages import AIMessage
> from langchain.messages import ToolMessage
>
> # After a model makes a tool call
> # (Here, we demonstrate manually creating the messages for brevity)
> ai_message = AIMessage(
>     content=[],
>     tool_calls=[{
>         "name": "get_weather",
>         "args": {"location": "San Francisco"},
>         "id": "call_123"
>     }]
> )
>
> # Execute tool and create result message
> weather_result = "Sunny, 72°F"
> tool_message = ToolMessage(
>     content=weather_result,
>     tool_call_id="call_123"  # Must match the call ID
> )
>
> # Continue conversation
> messages = [
>     HumanMessage("What's the weather in San Francisco?"),
>     ai_message,  # Model's tool call
>     tool_message,  # Tool execution result
> ]
> response = model.invoke(messages)  # Model processes the result
> ```
>
> **Sources**
> - Messages › Message types > Tool message

**Check:** correct, and the code matches the page line for line: imports, comments, `"Sunny, 72°F"` and `tool_call_id="call_123"`. `HumanMessage` is used without an import because the page's own example has the same gap, so the code was copied faithfully rather than changed.

#### 6. ✅ answered correctly (short warning near the end of the page)
**Q:** Is it safe to call load() on serialized messages that come from users?

**A:**
> No. load() instantiates Python objects and can trigger side effects during deserialization. You should never call load() on data from an untrusted or unauthenticated source.
>
> **Sources**
> - Messages › Serialization

**Check:** correct. It matches the page's warning in the Serialization section. The question says "from users" while the page says "untrusted or unauthenticated source".
