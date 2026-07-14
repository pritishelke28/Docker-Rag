"""
Docket — a document-grounded research assistant (RAG chatbot) powered by Groq.

Pipeline:
  1. Ingest PDFs/TXT files -> chunk -> embed -> store in ChromaDB
  2. On chat: embed the question -> retrieve top matching chunks
  3. Build a context-grounded prompt -> ask Groq -> return answer + sources
"""
import logging
logging.getLogger('chromadb').setLevel(logging.ERROR)
import os
import uuid
from pathlib import Path

os.environ["ANONYMIZED_TELEMETRY"] = "False"  # silence ChromaDB's telemetry warnings

from flask import Flask, render_template, request, jsonify
from dotenv import load_dotenv
import chromadb
from chromadb.utils import embedding_functions
from pypdf import PdfReader
from groq import Groq  # <-- Swapped from anthropic

load_dotenv()

APP_ROOT = Path(__file__).parent
UPLOAD_DIR = APP_ROOT / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

ALLOWED_EXTENSIONS = {"pdf", "txt"}
CHUNK_SIZE = 900
CHUNK_OVERLAP = 150
TOP_K = 4

# Recommended Groq Models: 
# - "llama-3.3-70b-versatile" (high accuracy, great for RAG)
# - "llama-3.1-8b-instant" (ultra-fast, extremely cost-effective)
MODEL_NAME = "llama-3.3-70b-versatile" 

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Vector store (ChromaDB, persisted locally, local embedding model so you
# don't need a second API key just to embed text)
# ---------------------------------------------------------------------------
chroma_client = chromadb.PersistentClient(path=str(APP_ROOT / "chroma_db"))
embedding_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
    model_name="all-MiniLM-L6-v2"
)
collection = chroma_client.get_or_create_collection(
    name="docket_documents",
    embedding_function=embedding_fn,
)

# ---------------------------------------------------------------------------
# Groq client
# ---------------------------------------------------------------------------
api_key = os.environ.get("GROQ_API_KEY")
groq_client = Groq(api_key=api_key) if api_key else None

SYSTEM_PROMPT = (
    "You are Docket, a precise research assistant that answers questions "
    "strictly from the case documents provided as context. Rules:\n"
    "- Use ONLY the provided context excerpts to answer.\n"
    "- If the context does not contain the answer, say so plainly instead of guessing.\n"
    "- When you use a fact from the context, cite it inline like (source.pdf, chunk 3).\n"
    "- Be concise and direct. No filler, no apologizing.\n"
)


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP):
    """Simple sliding-window chunker with overlap so context isn't cut mid-thought."""
    text = " ".join(text.split())  # normalize whitespace
    if not text:
        return []
    chunks = []
    start = 0
    while start < len(text):
        end = start + chunk_size
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = end - overlap
    return [c for c in chunks if c]


def extract_text(path: Path, ext: str) -> str:
    if ext == "pdf":
        reader = PdfReader(str(path))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    return path.read_text(errors="ignore")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/documents", methods=["GET"])
def list_documents():
    """Return distinct source filenames currently in the vector store."""
    data = collection.get(include=["metadatas"])
    sources = {}
    for meta in data.get("metadatas", []):
        src = meta.get("source", "unknown")
        sources[src] = sources.get(src, 0) + 1
    docs = [{"name": name, "chunks": count} for name, count in sources.items()]
    return jsonify({"documents": docs})


@app.route("/api/ingest", methods=["POST"])
def ingest():
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]
    filename = file.filename or ""

    if not filename or not allowed_file(filename):
        return jsonify({"error": "Only .pdf and .txt files are supported"}), 400

    ext = filename.rsplit(".", 1)[1].lower()
    save_path = UPLOAD_DIR / filename
    file.save(save_path)

    try:
        text = extract_text(save_path, ext)
    except Exception as exc:  # malformed PDF etc.
        return jsonify({"error": f"Could not read file: {exc}"}), 400

    chunks = chunk_text(text)
    if not chunks:
        return jsonify({"error": "No extractable text found in that file"}), 400

    ids = [f"{filename}-{i}-{uuid.uuid4().hex[:8]}" for i in range(len(chunks))]
    metadatas = [{"source": filename, "chunk": i} for i in range(len(chunks))]
    collection.add(documents=chunks, ids=ids, metadatas=metadatas)

    return jsonify({"message": f"Ingested {filename}", "chunks": len(chunks)})


@app.route("/api/chat", methods=["POST"])
def chat():
    if groq_client is None:
        return jsonify({
            "error": "Server is missing GROQ_API_KEY. Add it to your .env file and restart."
        }), 500

    data = request.get_json(force=True) or {}
    message = (data.get("message") or "").strip()
    history = data.get("history") or []

    if not message:
        return jsonify({"error": "Empty message"}), 400

    count = collection.count()
    sources = []
    context_text = "No documents have been ingested yet."

    if count > 0:
        results = collection.query(query_texts=[message], n_results=min(TOP_K, count))
        docs = results.get("documents", [[]])[0]
        metas = results.get("metadatas", [[]])[0]

        blocks = []
        for doc, meta in zip(docs, metas):
            src, ch = meta.get("source"), meta.get("chunk")
            blocks.append(f"[{src} | chunk {ch}]\n{doc}")
            sources.append({"source": src, "chunk": ch, "snippet": doc[:240]})
        context_text = "\n\n---\n\n".join(blocks)

    # Reconstruct history using OpenAI-compatible payload architecture
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    
    for turn in history[-6:]:
        role = turn.get("role")
        content = turn.get("content")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})

    messages.append({
        "role": "user",
        "content": f"Context excerpts:\n{context_text}\n\nQuestion: {message}",
    })

    # Groq uses standard OpenAI-compatible Chat Completions
    response = groq_client.chat.completions.create(
        model=MODEL_NAME,
        max_tokens=1024,
        messages=messages,
    )

    answer = response.choices[0].message.content

    return jsonify({"answer": answer, "sources": sources})


@app.route("/api/reset", methods=["POST"])
def reset():
    """Wipe the vector store — useful while testing."""
    chroma_client.delete_collection("docket_documents")
    global collection
    collection = chroma_client.get_or_create_collection(
        name="docket_documents",
        embedding_function=embedding_fn,
    )
    return jsonify({"message": "Vector store cleared"})


if __name__ == "__main__":
    app.run(debug=True, port=5000)