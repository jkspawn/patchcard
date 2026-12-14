"""uvicorn 진입점: uv run uvicorn patchcard.main:app --reload"""
from .web import create_app

app = create_app()
