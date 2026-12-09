import io
from typing import Literal
from fastapi import FastAPI, UploadFile, HTTPException
from fastapi.responses import FileResponse, Response
from openai import APIConnectionError
from pdfplumber.utils.exceptions import PdfminerException
from pydantic import BaseModel, Field

import datetime as dt
from pathlib import Path

from app import storage
from app.agent import run_agent

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
app = FastAPI(title = "LemonADE")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


class Transaction(BaseModel):
    date: dt.date
    description: str
    amount: float
    kind: str
    page: int

class Summary(BaseModel):
    transaction_count: int
    total_spending: float
    opening_balance: float | None
    closing_balance: float | None
    reconciled: bool | None
    gap: float | None = None  # how far the transactions are from the balances; 0 when they add up
    layout: str | None = None  # which bank layout read the statement, e.g. "RBC chequing"

class ParsedStatement(BaseModel):
    id: int | None = None  # its id in the saved history
    filename: str
    summary: Summary
    transactions: list[Transaction]
    duplicate_of: str | None = None  # file name of the saved copy, when this statement was saved before


@app.get("/statements", response_model=list[ParsedStatement])
def saved_statements():
    """Every statement saved so far, oldest upload first."""
    return storage.list_statements()


@app.delete("/statements/{statement_id}", status_code=204)
def forget_statement(statement_id: int):
    if not storage.delete_statement(statement_id):
        raise HTTPException(404, "No saved statement with this id")


class TransferRule(BaseModel):
    id: int
    pattern: str


class NewTransferRule(BaseModel):
    # at least 3 characters, so a rule can't match nearly every transaction
    pattern: str = Field(min_length=3, max_length=80)


@app.get("/transfer-rules", response_model=list[TransferRule])
def transfer_rules():
    """Text that marks a transaction as a transfer between your own accounts."""
    return storage.list_transfer_rules()


@app.post("/transfer-rules", response_model=TransferRule)
def add_transfer_rule(rule: NewTransferRule):
    pattern = rule.pattern.strip()
    if len(pattern) < 3:
        raise HTTPException(422, "Use at least 3 characters")
    return storage.add_transfer_rule(pattern)


@app.delete("/transfer-rules/{rule_id}", status_code=204)
def forget_transfer_rule(rule_id: int):
    if not storage.delete_transfer_rule(rule_id):
        raise HTTPException(404, "No transfer rule with this id")


@app.post("/statements/parse", response_model=ParsedStatement)
def parse_uploaded_statement(
    file: UploadFile,
    format: Literal["json", "csv"] = "json"
):
    content = file.file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File size exceeds the maximum limit (10 MB)")
    if not content.startswith(b"%PDF"):          # check the bytes, not the filename
        raise HTTPException(415, "Upload a PDF statement")

    try:
        out = run_agent(io.BytesIO(content))
    except PdfminerException as e:
        raise HTTPException(422, f"Could not read this statement: {e}")
    except APIConnectionError:
        raise HTTPException(503, "LLM server unreachable. Is LM Studio running?")

    if "df" not in out:
        raise HTTPException(422, "Could not read this statement")

    df = out["df"]
    summary = Summary(**out)
    filename = file.filename or "statement.pdf"
    transactions = [Transaction(**t) for t in df.assign(date=df["date"].dt.date).to_dict(orient="records")]

    # Remember it, unless the same statement was saved before.
    statement_id, duplicate_of = storage.save_statement(
        filename, summary.model_dump(), [t.model_dump() for t in transactions]
    )

    if format == "csv":
        name = filename.rsplit(".", 1)[0]
        return Response(df.to_csv(index=False, date_format="%Y-%m-%d"), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})

    # Answer with the saved version, so transfer rules apply just as in the history.
    return ParsedStatement(**storage.get_statement(statement_id), duplicate_of=duplicate_of)

def main():
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)

if __name__ == "__main__":
    main()