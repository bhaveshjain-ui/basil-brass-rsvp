from basil_brass.api import app  # noqa: F401  (Vercel and `uvicorn app:app` load this)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
