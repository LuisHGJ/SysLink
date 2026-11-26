"""Testes de regressão da revisão de segurança (v0.4.1).

Cobre os pontos que já falharam ou que são fáceis de quebrar sem aviso:
dedupe de lead sem Instagram, CSV injection, headers de segurança,
limite de corpo (413), segredo fraco em produção e claims obrigatórias
do JWT.
"""
import csv
import io

import pytest
from jose import jwt
from pydantic import ValidationError

from app.config import Settings, settings
from app.services.auth_service import ALGORITHM, create_access_token, decode_access_token

OVER_BODY_LIMIT = 1_048_576 + 1


def _lead(**overrides):
    base = {
        "nome": "Lead",
        "produto": "Portfólio",
        "dificuldade": "Fácil",
    }
    base.update(overrides)
    return base


# ── Dedupe de lead (não pode ser mascarado por ILIKE vazio) ──────────
class TestLeadDedupe:
    def test_lead_sem_instagram_nao_deduplica(self, client):
        """Criar dois leads SEM Instagram deve criar DOIS leads.

        Antes, `ILIKE ''` casava com qualquer lead do usuário e a segunda
        criação devolvia o primeiro lead (no-op silencioso).
        """
        first = client.post("/api/v1/leads", json=_lead(nome="Primeiro"))
        second = client.post("/api/v1/leads", json=_lead(nome="Segundo"))

        assert first.status_code == 201
        assert second.status_code == 201
        assert first.json()["id"] != second.json()["id"]
        assert len(client.get("/api/v1/leads").json()) == 2

    def test_lead_com_instagram_deduplica(self, client):
        first = client.post(
            "/api/v1/leads", json=_lead(nome="Original", instagram="@cliente")
        )
        second = client.post(
            "/api/v1/leads", json=_lead(nome="Duplicado", instagram="@cliente")
        )

        assert first.status_code == 201
        assert first.json()["id"] == second.json()["id"]
        assert len(client.get("/api/v1/leads").json()) == 1

    def test_instagram_e_match_literal_nao_curinga(self, client):
        """`%`/`_` no Instagram não podem casar com outros leads."""
        real = client.post(
            "/api/v1/leads", json=_lead(nome="Real", instagram="@real")
        )
        wildcard = client.post(
            "/api/v1/leads", json=_lead(nome="Curinga", instagram="%")
        )

        assert real.status_code == 201
        assert wildcard.status_code == 201
        assert real.json()["id"] != wildcard.json()["id"]
        assert len(client.get("/api/v1/leads").json()) == 2


# ── CSV injection ───────────────────────────────────────────────────
class TestCsvInjection:
    def test_campos_com_formula_recebem_apostrofo(self, client):
        client.post("/api/v1/leads", json=_lead(nome="=cmd|' /C calc'!A0"))
        client.post("/api/v1/leads", json=_lead(nome="-1+2"))
        client.post("/api/v1/leads", json=_lead(nome="@SUM(A1:A2)"))
        client.post("/api/v1/leads", json=_lead(nome="Lead normal"))

        resp = client.get("/api/v1/leads/export")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/csv")

        rows = list(csv.reader(io.StringIO(resp.text), delimiter=";"))
        nomes = {row[0] for row in rows[1:]}

        assert "'=cmd|' /C calc'!A0" in nomes
        assert "'-1+2" in nomes
        assert "'@SUM(A1:A2)" in nomes
        # Campo inofensivo passou intacto.
        assert "Lead normal" in nomes
        # Nenhuma célula começa com caractere de fórmula.
        assert all(not nome.startswith(("=", "+", "-", "@")) for nome in nomes)

    def test_cabecalho_do_csv_continua_estavel(self, client):
        resp = client.get("/api/v1/leads/export")
        header = resp.text.splitlines()[0]
        assert header.startswith("Nome;Empresa;Contato;Instagram")


# ── Headers de segurança ────────────────────────────────────────────
class TestSecurityHeaders:
    def test_headers_presentes_em_health(self, client):
        resp = client.get("/health")

        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["referrer-policy"] == "no-referrer"
        assert resp.headers["cross-origin-opener-policy"] == "same-origin"
        assert "geolocation=()" in resp.headers["permissions-policy"]

    def test_api_nao_e_cacheavel(self, client):
        resp = client.get("/api/v1/leads")
        assert resp.headers["cache-control"] == "no-store"

    def test_request_id_malicioso_e_substituido(self, client):
        resp = client.get("/health", headers={"x-request-id": "abc\ndef: injected"})
        request_id = resp.headers["x-request-id"]

        assert "\n" not in request_id
        assert "\r" not in request_id
        assert request_id != "abc\ndef: injected"

    def test_request_id_valido_e_preservado(self, client):
        resp = client.get("/health", headers={"x-request-id": "trace-123_ok"})
        assert resp.headers["x-request-id"] == "trace-123_ok"


# ── Limite de corpo (413) ───────────────────────────────────────────
class TestBodyLimit:
    def test_corpo_acima_de_1_mib_retorna_413(self, client):
        resp = client.post(
            "/api/v1/auth/login",
            content=b"x" * OVER_BODY_LIMIT,
            headers={"content-type": "application/json"},
        )

        assert resp.status_code == 413
        assert resp.headers["content-type"].startswith("application/problem+json")
        assert resp.json()["status"] == 413
        # 413 também carrega os headers de segurança e o request id.
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-request-id"]

    def test_corpo_normal_nao_e_afetado(self, client):
        resp = client.post("/api/v1/leads", json=_lead(nome="Pequeno"))
        assert resp.status_code == 201


# ── SECRET_KEY em produção ──────────────────────────────────────────
class TestSecretKey:
    @pytest.mark.parametrize(
        "weak",
        [
            "dev-secret-key-change-me",
            "your-256-bit-secret-key-change-in-production",
            "curta",
            "",
        ],
    )
    def test_secret_fraca_impede_boot_em_producao(self, weak):
        with pytest.raises(ValidationError):
            Settings(environment="production", secret_key=weak)

    def test_secret_forte_aceita_em_producao_e_desliga_docs(self):
        s = Settings(environment="production", secret_key="s" * 48)
        assert s.is_production is True
        assert s.secret_key == "s" * 48
        assert s.docs_enabled is False

    def test_dev_aceita_secret_de_exemplo(self):
        s = Settings(
            environment="development", secret_key="dev-secret-key-change-me"
        )
        assert s.is_production is False
        assert s.docs_enabled is True

    def test_enable_docs_explicito_vence_o_padrao(self):
        s = Settings(
            environment="production", secret_key="s" * 48, enable_docs=True
        )
        assert s.docs_enabled is True


# ── Claims obrigatórias do JWT ──────────────────────────────────────
class TestJwtClaims:
    def test_token_sem_exp_e_recusado(self):
        """python-jose ignora options={"require"}; a checagem é nossa."""
        token = jwt.encode({"sub": "1"}, settings.secret_key, algorithm=ALGORITHM)
        assert decode_access_token(token) is None

    def test_token_sem_sub_e_recusado(self):
        token = jwt.encode(
            {"exp": 9_999_999_999}, settings.secret_key, algorithm=ALGORITHM
        )
        assert decode_access_token(token) is None

    def test_sub_invalido_e_recusado(self):
        token = jwt.encode(
            {"sub": "0", "exp": 9_999_999_999},
            settings.secret_key,
            algorithm=ALGORITHM,
        )
        assert decode_access_token(token) is None

    def test_token_assinado_com_outro_segredo_e_recusado(self):
        token = jwt.encode(
            {"sub": "1", "exp": 9_999_999_999},
            "outro-segredo-qualquer-com-tamanho-suficiente",
            algorithm=ALGORITHM,
        )
        assert decode_access_token(token) is None

    def test_token_legitimo_volta_o_user_id(self):
        token = create_access_token(42)
        assert decode_access_token(token) == 42
