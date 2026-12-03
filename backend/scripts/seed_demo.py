#!/usr/bin/env python
"""Seed de demonstração — usuário, leads e conversa com credenciais conhecidas.

Por que existe: testar o assistente (ou qualquer tela) exige entrar na
aplicação, e o `docs/demo_seed.sql` antigo trazia um hash bcrypt cuja senha
não estava documentada. Este script garante um usuário verificado com senha
conhecida e dados de exemplo, de forma **idempotente**: rodar de novo
redefine a senha e não duplica lead nem conversa.

Uso (dentro do backend, com o mesmo `.env` do app):

    python scripts/seed_demo.py

Credenciais: demo@syslink.dev / demo12345
"""
import sys
from pathlib import Path

# Rodando `python scripts/seed_demo.py`, o sys.path ganha /app/scripts —
# não /app. Sem isto o import de `app.*` falha dentro do container.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy.orm import Session  # noqa: E402

from app.database import Base, engine  # noqa: E402
from app.models.lead_model import Lead
from app.models.message_model import Message
from app.models.settings_model import UserSettings
from app.models.user_model import User
from app.services.auth_service import hash_password

DEMO_EMAIL = "demo@syslink.dev"
DEMO_PASSWORD = "demo12345"

LEADS = [
    {
        "nome": "Marina Costa",
        "empresa": "Marina Fit",
        "contato": "marina@marinafit.com.br",
        "instagram": "@marina.fit",
        "produto": "Link Tree",
        "dificuldade": "Fácil",
        "status": "Negociando",
        "ultimo_contato": "2026-11-21T14:30:00",
        "arquivos": [],
    },
    {
        "nome": "Rafael Duarte",
        "empresa": "Barbearia Duarte",
        "contato": "(11) 98812-4477",
        "instagram": "@barbearia.duarte",
        "produto": "Página de vendas",
        "dificuldade": "Médio",
        "status": "Aguardando resposta",
        "ultimo_contato": "2026-11-20T10:05:00",
        "arquivos": [],
    },
    {
        "nome": "Juliana Prado",
        "empresa": "Doces da Ju",
        "instagram": "@docesdaju.sp",
        "produto": "Link Tree",
        "dificuldade": "Fácil",
        "status": "Não contatado",
        "arquivos": [],
    },
    {
        "nome": "Carlos Menezes",
        "empresa": "CM Engenharia",
        "contato": "carlos@cmeng.com",
        "instagram": "@cm.engenharia",
        "produto": "Sistema",
        "dificuldade": "Difícil",
        "status": "Fechado",
        "ultimo_contato": "2026-11-18T16:45:00",
        "arquivos": ["proposta_v3.pdf"],
    },
    {
        "nome": "Thiago Nunes",
        "empresa": "Nunes Music",
        "contato": "(21) 99771-2200",
        "instagram": "@nunes.music",
        "produto": "Página de vendas",
        "dificuldade": "Médio",
        "status": "Negado",
        "motivo_perda": "Orçamento acima do esperado dele",
        "ultimo_contato": "2026-11-10T11:15:00",
        "arquivos": [],
    },
    {
        "nome": "Patrícia Alves",
        "empresa": "Paiva Clínica",
        "contato": "contato@paivaclinica.com.br",
        "instagram": "@paiva.clinica",
        "produto": "Sistema",
        "dificuldade": "Difícil",
        "status": "Em desenvolvimento",
        "ultimo_contato": "2026-11-22T15:00:00",
        "arquivos": ["briefing.docx", "contrato.pdf"],
    },
    {
        "nome": "Amanda Rocha",
        "empresa": "Amanda Labels",
        "contato": "amanda@labels.com",
        "instagram": "@amanda.labels",
        "produto": "Link Tree",
        "dificuldade": "Médio",
        "status": "Aguardando resposta",
        "ultimo_contato": "2026-11-23T08:40:00",
        "arquivos": [],
    },
]

MENSAGENS = [
    (
        "cliente",
        "Oi! Vi seu trabalho e fiquei interessada na página de links. Quanto custa?",
        None,
    ),
    (
        "vendedor",
        "Oi, Marina! Que bom que gostou. O investimento é de R$ 497, com página "
        "pronta em até 5 dias úteis e ajustes inclusos.",
        "O cliente demonstrou interesse direto; respondi com o preço configurado, "
        "sem abrir margem de negociação na primeira resposta.",
    ),
    (
        "cliente",
        "Fica um pouco acima do que eu tinha pensado... dá para parcelar?",
        None,
    ),
    (
        "vendedor",
        "Dá sim, Marina. Parcelo em até 6x de R$ 82,83 sem juros. Se preferir, "
        "fechamos hoje e eu começo o briefing ainda esta semana.",
        "Ele pediu parcelamento, não recusou o valor. Ofereço a forma de pagamento "
        "que reduz a barreira e trago uma ação de fechamento com prazo.",
    ),
]


def _usuario(db: Session) -> User:
    """Cria o usuário demo ou garante a senha conhecida (idempotente)."""
    user = db.query(User).filter(User.email == DEMO_EMAIL).first()
    if user is None:
        user = User(
            email=DEMO_EMAIL,
            password_hash=hash_password(DEMO_PASSWORD),
            email_verified=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        print(f"usuario criado: {DEMO_EMAIL}")
        return user

    # O hash antigo do seed SQL não tinha senha documentada: redefine.
    user.password_hash = hash_password(DEMO_PASSWORD)
    user.email_verified = True
    db.commit()
    print(f"usuario existente: senha redefinida para {DEMO_EMAIL}")
    return user


def _settings(db: Session, user: User) -> None:
    if db.query(UserSettings).filter(UserSettings.user_id == user.id).first():
        return
    db.add(
        UserSettings(
            user_id=user.id,
            preco=497,
            nome_vendedor="Luis Enrique",
            empresa="SysLink Studio",
            tom_voz=(
                "Descomplicado, direto e um pouco informal. "
                "Sem jargão técnico exagerado."
            ),
        )
    )
    db.commit()


def _leads(db: Session, user: User) -> None:
    existentes = {
        lead.nome for lead in db.query(Lead).filter(Lead.user_id == user.id).all()
    }
    criados = 0
    for dados in LEADS:
        if dados["nome"] in existentes:
            continue
        db.add(Lead(user_id=user.id, **dados))
        criados += 1
    if criados:
        db.commit()
    print(f"leads criados: {criados} (ja existiam {len(existentes)})")


def _conversa(db: Session, user: User) -> None:
    lead = (
        db.query(Lead)
        .filter(Lead.user_id == user.id, Lead.nome == "Marina Costa")
        .first()
    )
    if lead is None:
        return
    ja_tem = db.query(Message).filter(Message.lead_id == lead.id).count()
    if ja_tem:
        print(f"conversa preservada: {ja_tem} mensagens")
        return
    for autor, texto, raciocinio in MENSAGENS:
        db.add(
            Message(
                user_id=user.id,
                lead_id=lead.id,
                autor=autor,
                texto=texto,
                raciocinio=raciocinio,
            )
        )
    db.commit()
    print(f"conversa criada: {len(MENSAGENS)} mensagens")


def main() -> None:
    # Mesmo caminho do startup: cria o que faltar sem apagar nada.
    Base.metadata.create_all(bind=engine)
    with Session(engine) as db:
        user = _usuario(db)
        _settings(db, user)
        _leads(db, user)
        _conversa(db, user)
    print(f"\nOK. Entre com {DEMO_EMAIL} / {DEMO_PASSWORD}")


if __name__ == "__main__":
    main()
