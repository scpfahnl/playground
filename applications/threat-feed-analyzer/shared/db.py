import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

class Base(DeclarativeBase):
    pass


def create_db_engine():
    db_engine = create_engine(os.environ["DATABASE_URL"], pool_size=5, max_overflow=0)
    return db_engine, sessionmaker(bind=db_engine)
