import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

# Carrega o .env da raiz do projeto (fii-bot/.env)
ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")

BASE_URL = "https://brapi.dev/api"
FREE_V2_TEST_TICKERS = {"HGLG11", "MXRF11"}

SEGMENTOS_CONHECIDOS = {
    "HGLG11": "Tijolo - Logística",
    "XPML11": "Tijolo - Shoppings",
    "BTLG11": "Tijolo - Logística",
    "VISC11": "Tijolo - Shoppings",
    "MXRF11": "Papel - Recebíveis",
    "KNCR11": "Papel - Recebíveis",
    "CPTS11": "Papel - Recebíveis",
    "IRDM11": "Papel - Recebíveis",
    "KNRI11": "Tijolo - Híbrido",
    "XPLG11": "Tijolo - Logística",
}


def _headers(usar_token: bool = True) -> dict[str, str]:
    token = os.getenv("BRAPI_API_KEY", "").strip()
    if usar_token and token and not token.startswith("cole_"):
        return {"Authorization": f"Bearer {token}"}
    return {}


def _request_json(
    path: str, params: dict[str, Any] | None = None, usar_token: bool = True
) -> dict | None:
    url = f"{BASE_URL}{path}"
    for tentativa in range(2):
        resp = requests.get(url, params=params, headers=_headers(usar_token), timeout=15)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code == 429 and tentativa == 0:
            espera = int(resp.headers.get("Retry-After", "3"))
            time.sleep(min(espera, 5))
            continue
        if resp.status_code in (401, 403):
            return None
        resp.raise_for_status()
    return None


def _request_fii_v2(
    path: str, ticker: str, extra_params: dict[str, Any] | None = None
) -> dict | None:
    """Tenta com token (Pro). Se retornar 403 em HGLG11/MXRF11, usa o modo de teste gratuito sem token."""
    params = {"symbols": ticker, **(extra_params or {})}
    data = _request_json(path, params=params, usar_token=True)
    if data is None and ticker in FREE_V2_TEST_TICKERS:
        data = _request_json(path, params=params, usar_token=False)
    return data


def _pick(d: dict, *keys: str, default: Any = None) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def _normalizar_data(data_str: str | None) -> str | None:
    if not data_str:
        return None
    texto = str(data_str).strip()
    return texto[:10] if len(texto) >= 10 else None


def consultar_fii_brapi(ticker: str, cached: dict | None = None) -> dict:
    """Consulta cotação, indicadores e dividendos do FII via Brapi no formato do SQLite."""
    ticker = ticker.strip().upper().replace(".SA", "")

    # 1. Cotação básica (funciona em qualquer plano da Brapi)
    quote_resp = _request_json(f"/quote/{ticker}", usar_token=True)
    if not quote_resp or not quote_resp.get("results"):
        raise ValueError(f"Brapi não retornou cotação para {ticker}. Verifique BRAPI_API_KEY no .env.")

    q = quote_resp["results"][0]
    preco = float(q["regularMarketPrice"])
    variacao_dia_pct = round(float(q.get("regularMarketChangePercent") or 0.0), 2)
    fonte = "brapi_quote"

    # Valores iniciais vindos do cache (caso o ativo não tenha v2 no plano gratuito)
    vp = float(cached["vp"]) if cached and cached.get("vp") else 0.0
    dy_12m = float(cached["dy_12m"]) if cached and cached.get("dy_12m") else 0.0
    ultimo_div = float(cached["ultimo_div"]) if cached and cached.get("ultimo_div") else 0.0
    vacancia = cached.get("vacancia") if cached else None
    segmento = (
        cached["segmento"]
        if cached and cached.get("segmento") and cached["segmento"] != "Outro"
        else SEGMENTOS_CONHECIDOS.get(ticker, "Outro")
    )
    data_com = cached.get("data_com") if cached else None
    data_pag = cached.get("data_pag") if cached else None

    # 2. Indicadores v2 de FII (VP, P/VP, DY, vacância, segmento)
    try:
        ind_resp = _request_fii_v2("/v2/fii/indicators", ticker)
        if ind_resp:
            itens = ind_resp.get("indicators") or ind_resp.get("results") or ind_resp.get("data") or []
            if isinstance(itens, list) and itens:
                ind = itens[0]
                p_vp_api = _pick(ind, "pvp", "priceToBook", "p_vp")
                vp_api = _pick(ind, "netAssetValuePerShare", "equityValuePerShare", "vp", "bookValue")
                dy_api = _pick(ind, "dividendYield12m", "dividendYield", "dy12m")
                vac_api = _pick(ind, "vacancyRate", "vacanciaFisica", "vacancia")
                seg_nome = _pick(ind, "segmentoAtuacao", "segment", "segmentType")

                if vp_api:
                    vp = float(vp_api)
                elif p_vp_api and float(p_vp_api) > 0:
                    vp = round(preco / float(p_vp_api), 2)

                if dy_api is not None:
                    dy_val = float(dy_api)
                    # Mantém padrão em porcentagem (ex.: 9.21 para 9,21%)
                    dy_12m = round(dy_val * 100, 2) if dy_val <= 1.0 else round(dy_val, 2)

                if vac_api is not None:
                    vac_val = float(vac_api)
                    vacancia = round(vac_val * 100, 2) if vac_val <= 1.0 else round(vac_val, 2)

                if seg_nome:
                    segmento = str(seg_nome)

                fonte = "brapi_v2_fii"
    except Exception as exc:
        print(f"[brapi] Aviso ao consultar indicators de {ticker}: {exc}", file=sys.stderr)

    # 3. Dividendos v2 de FII (filtra apenas RENDIMENTO e captura Data Com / Data Pagamento)
    try:
        inicio = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")
        div_resp = _request_fii_v2(
            "/v2/fii/dividends",
            ticker,
            extra_params={"startDate": inicio, "sortBy": "paymentDate", "sortOrder": "desc"},
        )
        if div_resp and div_resp.get("dividends"):
            rendimentos = [
                ev for ev in div_resp["dividends"]
                if str(ev.get("label", "RENDIMENTO")).upper() == "RENDIMENTO"
            ]
            if rendimentos:
                mais_recente = rendimentos[0]
                valor_recente = _pick(mais_recente, "rawRate", "rate")
                if valor_recente is not None:
                    ultimo_div = round(float(valor_recente), 4)

                data_com = _normalizar_data(mais_recente.get("lastDatePrior")) or data_com
                data_pag = _normalizar_data(mais_recente.get("paymentDate")) or data_pag

                soma_12m = sum(float(_pick(ev, "rawRate", "rate", default=0.0)) for ev in rendimentos)
                if soma_12m > 0 and preco > 0:
                    dy_12m = round((soma_12m / preco) * 100, 2)

                fonte = "brapi_v2_fii"
    except Exception as exc:
        print(f"[brapi] Aviso ao consultar dividends de {ticker}: {exc}", file=sys.stderr)

    p_vp = round(preco / vp, 2) if vp > 0 else 0.0

    return {
        "ticker": ticker,
        "segmento": segmento,
        "preco": round(preco, 2),
        "vp": round(vp, 2),
        "p_vp": p_vp,
        "dy_12m": dy_12m,
        "ultimo_div": ultimo_div,
        "vacancia": vacancia,
        "data_com": data_com,
        "data_pag": data_pag,
        "atualizado_em": datetime.now().isoformat(),
        "variacao_dia_pct": variacao_dia_pct,
        "fonte": fonte,
    }