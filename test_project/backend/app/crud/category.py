from sqlalchemy.orm import Session
from app.models.category import Category
from app.schemas.category import CategoryCreate


def get_categories(db: Session, category_type: str = None):
    query = db.query(Category)
    if category_type:
        query = query.filter(Category.type == category_type)
    return query.all()


def get_category(db: Session, category_id: int):
    return db.query(Category).filter(Category.id == category_id).first()


def create_category(db: Session, category: CategoryCreate):
    db_category = Category(name=category.name, type=category.type)
    db.add(db_category)
    db.commit()
    db.refresh(db_category)
    return db_category


def init_default_categories(db: Session):
    """Initialize default categories if none exist"""
    if db.query(Category).first() is None:
        expense_categories = [
            "食費", "日用品", "交通費", "住居費", "光熱費",
            "通信費", "医療費", "教育費", "娯楽費", "衣服費", "その他"
        ]
        income_categories = ["給与", "副業", "投資", "その他"]

        for name in expense_categories:
            db.add(Category(name=name, type="expense"))
        for name in income_categories:
            db.add(Category(name=name, type="income"))

        db.commit()
