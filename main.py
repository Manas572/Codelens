from fastapi import FastAPI

app = FastAPI(title="CodeLens API")


@app.get("/")
def root():
    return {"message": "Welcome to CodeLens"}


@app.get("/health")
def health_check():
    return {"status": "ok"}