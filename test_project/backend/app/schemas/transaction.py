from datetime import date
from pydantic import BaseModel
from typing import Optional


class TransactionBase(BaseModel):
    date: date
    amount: float
    category_id: int
    memo: Optional[str] = None


class TransactionCreate(TransactionBase):
    pass


class TransactionUpdate(BaseModel):
    date: Optional[date] = None
    amount: Optional[float] = None
    category_id: Optional[int] = None
    memo: Optional[str] = None


class Transaction(TransactionBase):
    id: int

    class Config:
        from_attributes = True
