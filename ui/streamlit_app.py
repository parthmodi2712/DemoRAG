"""Minimal UI. It only calls the API - no RAG logic lives here.

Run:  streamlit run ui/streamlit_app.py
"""
import os

import requests
import streamlit as st

API_URL = os.environ.get("API_URL", "http://127.0.0.1:8000").rstrip("/")

st.set_page_config(page_title="Docs Q&A", page_icon="📄")
st.title("Docs Q&A")
st.caption(f"API: {API_URL}")


def show_error(resp: requests.Response) -> None:
    try:
        err = resp.json()["error"]
        st.error(f"{resp.status_code} {err['code']}: {err['message']}")
    except Exception:
        st.error(f"{resp.status_code}: {resp.text[:500]}")


# ---------- 1. add pages ----------
st.subheader("Add a page")
url = st.text_input("URL to scrape and index", placeholder="https://...")
if st.button("Scrape & index"):
    if not url.strip():
        st.warning("Enter a URL first.")
    else:
        with st.spinner("Scraping and indexing..."):
            try:
                r = requests.post(f"{API_URL}/ingest", json={"urls": [url.strip()]}, timeout=600)
            except requests.RequestException as exc:
                st.error(f"Cannot reach the API: {exc}")
            else:
                if r.ok:
                    data = r.json()
                    sc, ix = data["scrape"], data["index"]
                    if sc["failed"]:
                        for f in sc["failed"]:
                            st.error(f"Failed: {f['url']} ({f['status']}: {f.get('error')})")
                    if sc["duplicates"]:
                        st.info(f"Duplicate URL(s) skipped: {sc['duplicates']}")
                    if ix["added"] or ix["updated"]:
                        st.success(f"Indexed: {', '.join(ix['added'] + ix['updated'])}")
                    elif ix["unchanged"]:
                        st.info("Page already indexed and unchanged.")
                    st.caption(f"Total chunks in index: {ix['total_chunks']}")
                else:
                    show_error(r)

st.divider()

# ---------- 2. ask ----------
st.subheader("Ask a question")
question = st.text_input("Question", placeholder="How do I define a readiness probe?")
if st.button("Ask"):
    if not question.strip():
        st.warning("Enter a question first.")
    else:
        with st.spinner("Thinking..."):
            try:
                r = requests.post(f"{API_URL}/ask", json={"question": question}, timeout=180)
            except requests.RequestException as exc:
                st.error(f"Cannot reach the API: {exc}")
                r = None
        if r is not None:
            if not r.ok:
                show_error(r)
            else:
                data = r.json()
                if data["refused"]:
                    st.error(f"REFUSED: {data['answer']}  (reason: {data['refusal_reason']})")
                else:
                    st.markdown(data["answer"])
                    st.markdown("**Sources**")
                    for s in data["sources"]:
                        st.markdown(f"- [{s['page_title']} › {s['section']}]({s['url']})")
