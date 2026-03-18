from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from app.database import get_db
from app.crud.category import get_categories, init_default_categories

router = APIRouter(prefix="/api/categories", tags=["categories"])


@router.get("/")
def get_categories_endpoint(db: Session = Depends(get_db)):
    init_default_categories(db)
    return get_categories(db)
