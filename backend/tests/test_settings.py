"""Testes das configurações do usuário (tela de abordagem)."""


class TestGetSettings:
    def test_default_when_never_configured(self, client):
        """GET sem linha → 200 com todos os campos nulos (sem preço)."""
        res = client.get("/api/v1/settings")
        assert res.status_code == 200
        assert res.json() == {
            "preco": None,
            "nome_vendedor": None,
            "empresa": None,
            "tom_voz": None,
        }

    def test_returns_saved_values(self, client):
        client.put(
            "/api/v1/settings",
            json={"preco": 97.5, "nome_vendedor": "Luis"},
        )
        res = client.get("/api/v1/settings")
        assert res.status_code == 200
        body = res.json()
        assert body["preco"] == 97.5
        assert body["nome_vendedor"] == "Luis"
        assert body["empresa"] is None

    def test_requires_auth(self, unauth_client):
        res = unauth_client.get("/api/v1/settings")
        assert res.status_code == 401


class TestUpdateSettings:
    def test_creates_on_first_save(self, client):
        res = client.put(
            "/api/v1/settings",
            json={
                "preco": 1200,
                "nome_vendedor": "Luis",
                "empresa": "SysLink",
                "tom_voz": "direto",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["preco"] == 1200
        assert body["nome_vendedor"] == "Luis"
        assert body["empresa"] == "SysLink"
        assert body["tom_voz"] == "direto"

    def test_partial_update_preserves_other_fields(self, client):
        client.put("/api/v1/settings", json={"preco": 97, "nome_vendedor": "Luis"})
        res = client.put("/api/v1/settings", json={"nome_vendedor": "Luis Silva"})
        assert res.status_code == 200
        body = res.json()
        assert body["nome_vendedor"] == "Luis Silva"
        assert body["preco"] == 97  # não foi tocado

    def test_null_clears_field(self, client):
        client.put("/api/v1/settings", json={"preco": 97})
        res = client.put("/api/v1/settings", json={"preco": None})
        assert res.status_code == 200
        assert res.json()["preco"] is None

    def test_empty_string_becomes_null(self, client):
        """Campo apagado no formulário (string vazia) = sem valor."""
        res = client.put("/api/v1/settings", json={"nome_vendedor": "   "})
        assert res.status_code == 200
        assert res.json()["nome_vendedor"] is None

    def test_rejects_extra_field(self, client):
        res = client.put("/api/v1/settings", json={"preco": 97, "hacker": 1})
        assert res.status_code == 422
        assert "campo não permitido" in res.json()["detail"]

    def test_rejects_negative_price(self, client):
        res = client.put("/api/v1/settings", json={"preco": -5})
        assert res.status_code == 422
        assert "valor abaixo do mínimo permitido" in res.json()["detail"]

    def test_requires_auth(self, unauth_client):
        res = unauth_client.put("/api/v1/settings", json={"preco": 97})
        assert res.status_code == 401
