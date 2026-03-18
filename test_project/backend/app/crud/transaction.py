from datetime import date
from sqlalchemy.orm import Session
from sqlalchemy import func
from app.models.transaction import Transaction
from app.models.category import Category
from app.schemas.transaction import TransactionCreate, TransactionUpdate


def get_transactions(db: Session, year: int = None, month: int = None, category_id: int = None, type: str = None):
    query = db.query(Transaction).join(Category)

    if year and month:
        query = query.filter(
            func.strftime("%Y", Transaction.date) == str(year),
            func.strftime("%m", Transaction.date) == f"{month:02d}"
        )

    if category_id:
        query = query.filter(Transaction.category_id == category_id)

    if type:
        query = query.filter(Category.type == type)

    return query.order_by(Transaction.date.desc()).all()


def get_transaction(db: Session, transaction_id: int):
    return db.query(Transaction).filter(Transaction.id == transaction_id).first()


def create_transaction(db: Session, transaction: TransactionCreate):
    db_transaction = Transaction(
        date=transaction.date,
        amount=transaction.amount,
        category_id=transaction.category_id,
        memo=transaction.memo
    )
    db.add(db_transaction)
    db.commit()
    db.refresh(db_transaction)
    return db_transaction


def update_transaction(db: Session, transaction_id: int, transaction: TransactionUpdate):
    db_transaction = db.query(Transaction).filter(Transaction.id == transaction_id).first()
    if db_transaction:
        update_data = transaction.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(db_transaction, field, value)
        db.commit()
        db.refresh(db_transaction)
    return db_transaction


def delete_transaction(db: Session, transaction_id: int):
    db_transaction = db.query(Transaction).filter(Transaction.id == transaction_id).first()
    if db_transaction:
        db.delete(db_transaction)
        db.commit()
    return True


def get_monthly_summary(db: Session, year: int, month: int):
    transactions = db.query(Transaction).join(Category).filter(
        func.strftime("%Y", Transaction.date) == str(year),
        func.strftime("%m", Transaction.date) == f"{month:02d}"
    ).all()

    income_total = sum(t.amount for t in transactions if t.amount > 0)
    expense_total = abs(sum(t.amount for t in transactions if t.amount < 0))

    return {
        "year": year,
        "month": month,
        "income": income_total,
        "expense": expense_total,
        "balance": income_total - expense_total
    }


def get_category_summary(db: Session, year: int, month: int):
    transactions = db.query(Transaction).join(Category).filter(
        func.strftime("%Y", Transaction.date) == str(year),
        func.strftime("%m", Transaction.date) == f"{month:02d}",
        Category.type == "expense"
    ).all()

    category_totals = {}
    for t in transactions:
        if t.amount < 0:
            cat_name = t.category.name
            category_totals[cat_name] = category_totals.get(cat_name, 0) + abs(t.amount)

    return category_totals


def get_monthly_trend(db: Session, current_year: int, current_month: int):
    trends = []
    for i in range(5, -1, -1):
        target_month = current_month - i
        target_year = current_year

        while target_month <= 0:
            target_month += 12
            target_year -= 1

        summary = get_monthly_summary(db, target_year, target_month)
        trends.append({
            "year": target_year,
            "month": target_month,
            "income": summary["income"],
            "expense": summary["expense"]
        })

    return trends
