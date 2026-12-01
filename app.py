import uvicorn

from basil_brass.api import app  # noqa: F401  (exposed for `uvicorn app:app`)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
