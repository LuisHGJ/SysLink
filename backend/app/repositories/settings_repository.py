"""Repository das configurações do usuário — acesso a dados via SQLAlchemy.

Linha única por `user_id` (upsert): o GET nunca deve inventar preço —
sem linha devolve None e o service responde com campos nulos.
"""
from sqlalchemy.orm import Session

from app.models.settings_model import UserSettings


class SettingsRepository:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def get(self) -> UserSettings | None:
        return (
            self.db.query(UserSettings)
            .filter(UserSettings.user_id == self.user_id)
            .first()
        )

    def save(self, data: dict) -> UserSettings:
        """Atualiza os campos informados; cria a linha na primeira vez."""
        row = self.get()
        if row is None:
            row = UserSettings(user_id=self.user_id, **data)
            self.db.add(row)
        else:
            for field, value in data.items():
                setattr(row, field, value)
        self.db.commit()
        self.db.refresh(row)
        return row
