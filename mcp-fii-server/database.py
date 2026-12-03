import os
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent

# Carrega as variaveis do .env localizado na raiz do projeto.
load_dotenv(ROOT_DIR / ".env")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY", "").strip()

TABLE_USERS = "users"
TABLE_PORTFOLIO = "portfolio_assets"

TIMEOUT = 15

def _validar_configuracao() -> None:
    """Verifica se as credenciais do Supabase estao configuradas."""

    if not SUPABASE_URL:
        raise RuntimeError(
            "SUPABASE_URL nao foi configurada no arquivo .env."
        )

    if not SUPABASE_SECRET_KEY:
        raise RuntimeError(
            "SUPABASE_SECRET_KEY nao foi configurada no arquivo .env."
        )


def _headers(prefer: str | None = None) -> dict[str, str]:
    """Monta os cabecalhos para requisicoes ao Supabase."""

    _validar_configuracao()

    headers = {
        "apikey": SUPABASE_SECRET_KEY,
        "Authorization": f"Bearer {SUPABASE_SECRET_KEY}",
        "Content-Type": "application/json",
    }

    if prefer:
        headers["Prefer"] = prefer

    return headers


def _request(
    method: str,
    table: str,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    prefer: str | None = None,
) -> Any:
    """Executa uma requisicao HTTP a API REST do Supabase."""

    url = f"{SUPABASE_URL}/rest/v1/{table}"

    try:
        response = requests.request(
            method=method,
            url=url,
            headers=_headers(prefer),
            params=params,
            json=body,
            timeout=TIMEOUT,
        )

        response.raise_for_status()

        if not response.content:
            return None

        return response.json()

    except requests.exceptions.HTTPError as exc:
        response = exc.response

        detalhes = response.text if response is not None else str(exc)

        raise RuntimeError(
            f"Erro HTTP ao acessar o Supabase: {detalhes}"
        ) from exc

    except requests.exceptions.RequestException as exc:
        raise RuntimeError(
            f"Falha de comunicacao com o Supabase: {exc}"
        ) from exc


def init_db() -> None:
    """
    Valida a configuracao do Supabase.

    As tabelas ja devem existir no banco PostgreSQL.
    Nenhum banco ou arquivo local sera criado.
    """

    _validar_configuracao()
    print("Conexao com Supabase configurada com sucesso.")


def obter_usuario_id(chat_id: str) -> str:
    """
    Localiza o usuario pela identificacao do Telegram.

    Retorna o UUID da coluna users.id.
    """

    chat_id = str(chat_id).strip()

    if not chat_id:
        raise ValueError("O chat_id nao pode estar vazio.")

    resultado = _request(
        method="GET",
        table=TABLE_USERS,
        params={
            "select": "id",
            "telegram_id": f"eq.{chat_id}",
            "limit": "1",
        },
    )

    if not resultado:
        raise ValueError(
            f"Usuario com telegram_id {chat_id} nao encontrado."
        )

    return str(resultado[0]["id"])


def listar_carteira(chat_id: str) -> list[dict[str, Any]]:
    """Retorna os ativos cadastrados na carteira do usuario."""

    user_id = obter_usuario_id(chat_id)

    resultado = _request(
        method="GET",
        table=TABLE_PORTFOLIO,
        params={
            "select": "ticker,cotas,preco_medio",
            "user_id": f"eq.{user_id}",
            "order": "ticker.asc",
        },
    )

    return resultado or []


def adicionar_ativo(
    chat_id: str,
    ticker: str,
    cotas: int,
    preco_medio: float,
) -> dict[str, Any]:
    """
    Adiciona um ativo ou atualiza seu registro existente.

    A combinacao user_id + ticker deve possuir uma restricao UNIQUE
    na tabela portfolio_assets.
    """

    user_id = obter_usuario_id(chat_id)

    ticker = ticker.strip().upper().replace(".SA", "")

    if not ticker:
        raise ValueError("O ticker nao pode estar vazio.")

    if int(cotas) <= 0:
        raise ValueError("A quantidade de cotas deve ser maior que zero.")

    if float(preco_medio) < 0:
        raise ValueError("O preco medio nao pode ser negativo.")

    dados = {
        "user_id": user_id,
        "ticker": ticker,
        "cotas": int(cotas),
        "preco_medio": float(preco_medio),
    }

    resultado = _request(
        method="POST",
        table=TABLE_PORTFOLIO,
        params={
            "on_conflict": "user_id,ticker",
        },
        body=dados,
        prefer="resolution=merge-duplicates,return=representation",
    )

    if not resultado:
        raise RuntimeError(
            "O Supabase nao retornou o registro atualizado da carteira."
        )

    return resultado[0]


def remover_ativo(chat_id: str, ticker: str) -> bool:
    """Remove um ativo da carteira do usuario."""

    user_id = obter_usuario_id(chat_id)

    ticker = ticker.strip().upper().replace(".SA", "")

    if not ticker:
        raise ValueError("O ticker nao pode estar vazio.")

    resultado = _request(
        method="DELETE",
        table=TABLE_PORTFOLIO,
        params={
            "user_id": f"eq.{user_id}",
            "ticker": f"eq.{ticker}",
            "select": "id",
        },
        prefer="return=representation",
    )

    return bool(resultado)
