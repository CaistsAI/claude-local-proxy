from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from app.database import get_db
from app.schemas.transaction import TransactionCreate, TransactionUpdate, Transaction
from app.crud.transaction import (
    get_transactions, get_transaction, create_transaction,
    update_transaction, delete_transaction, get_monthly_summary,
    get_category_summary, get_monthly_trend
)
from app.crud.category import init_default_categories

router = APIRouter(prefix="/api/transactions", tags=["transactions"])


@router.get("/", response_model=list[Transaction])
def get_transactions_endpoint(
    year: int = None,
    month: int = None,
    category_id: int = None,
    type: str = None,
    db: Session = Depends(get_db)
):
    init_default_categories(db)
    return get_transactions(db, year, month, category_id, type)


@router.post("/", response_model=Transaction)
def create_transaction_endpoint(transaction: TransactionCreate, db: Session = Depends(get_db)):
    init_default_categories(db)
    return create_transaction(db, transaction)


@router.get("/{transaction_id}", response_model=Transaction)
def get_transaction_endpoint(transaction_id: int, db: Session = Depends(get_db)):
    init_default_categories(db)
    transaction = get_transaction(db, transaction_id)
    if not transaction:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return transaction


@router.put("/{transaction_id}", response_model=Transaction)
def update_transaction_endpoint(
    transaction_id: int,
    transaction: TransactionUpdate,
    db: Session = Depends(get_db)
):
    init_default_categories(db)
    updated = update_transaction(db, transaction_id, transaction)
    if not updated:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return updated


@router.delete("/{transaction_id}")
def delete_transaction_endpoint(transaction_id: int, db: Session = Depends(get_db)):
    init_default_categories(db)
    delete_transaction(db, transaction_id)
    return {"message": "Transaction deleted"}


@router.get("/summary/monthly")
def get_monthly_summary_endpoint(year: int, month: int, db: Session = Depends(get_db)):
    init_default_categories(db)
    return get_monthly_summary(db, year, month)


@router.get("/summary/category")
def get_category_summary_endpoint(year: int, month: int, db: Session = Depends(get_db)):
    init_default_categories(db)
    return get_category_summary(db, year, month)


@router.get("/summary/trend")
def get_monthly_trend_endpoint(
    year: int = None,
    month: int = None,
    db: Session = Depends(get_db)
):
    init_default_categories(db)
    if not year or not month:
        today = date.today()
        year = today.year
        month = today.month
    return get_monthly_trend(db, year, month)
