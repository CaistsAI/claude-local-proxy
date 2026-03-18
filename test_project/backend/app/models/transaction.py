from datetime import date
from sqlalchemy import Column, Integer, Float, String, Date, ForeignKey
from sqlalchemy.orm import relationship

from app.database import Base


class Transaction(Base):
    __tablename__ = "transactions"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    date = Column(Date, nullable=False, default=date.today)
    amount = Column(Float, nullable=False)  # 正：収入、負：支出
    category_id = Column(Integer, ForeignKey("categories.id"), nullable=False)
    memo = Column(String(200), nullable=True)

    category = relationship("Category", back_populates="transactions")
