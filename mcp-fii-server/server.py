import json
import math
from datetime import datetime, timedelta
from pathlib import Path

import yfinance as yf
from mcp.server.fastmcp import FastMCP
from pypdf import PdfReader

from database import get_connection, init_db

# Garante que o banco existe assim que o servidor iniciar
init_db()

mcp = FastMCP("fii-mcp-server")
DOCS_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "docs_cache"

# Mapa simples de segmentos para os FIIs mais comuns (evita erro se a API não informar)
SEGMENTOS_CONHECIDOS = {
    "HGLG11": "Tijolo - Logística",
    "XPML11": "Tijolo - Shoppings",
    "BTLG11": "Tijolo - Logística",
    "VISC11": "Tijolo - Shoppings",
    "MXRF11": "Papel - Recebíveis",
    "KNCR11": "Papel - Recebíveis",
    "CPTS11": "Papel - Recebíveis",
    "BCFF11": "FOF",
}


def _normalizar_ticker(ticker: str) -> str:
    return ticker.strip().upper().replace(".SA", "")


def _buscar_dados_fii(ticker: str) -> dict:
    """Busca no cache do SQLite (válido por 15 min) ou consulta o yfinance."""
    ticker = _normalizar_ticker(ticker)
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM ativos_cache WHERE ticker = ?", (ticker,)
    ).fetchone()

    if row and row["atualizado_em"]:
        atualizado = datetime.fromisoformat(row["atualizado_em"])
        if datetime.now() - atualizado < timedelta(minutes=15):
            conn.close()
            return dict(row)

    # Consulta gratuita no Yahoo Finance (ativos da B3 terminam em .SA)
    ativo = yf.Ticker(f"{ticker}.SA")
    info = ativo.info or {}
    hist = ativo.history(period="5d")

    preco = float(hist["Close"].iloc[-1]) if not hist.empty else float(info.get("regularMarketPrice") or 0)
    vp = float(info.get("bookValue") or 0)
    p_vp = round(preco / vp, 2) if vp > 0 else 0.0

    # Calcula dividendos reais pagos nos últimos 12 meses
    divs = ativo.dividends
    div_12m = 0.0
    ultimo_div = 0.0
    if divs is not None and not divs.empty:
        divs_recentes = divs.tail(12)
        div_12m = float(divs_recentes.sum())
        ultimo_div = float(divs_recentes.iloc[-1])

    dy_12m = round((div_12m / preco) * 100, 2) if preco > 0 else 0.0
    segmento = SEGMENTOS_CONHECIDOS.get(ticker, "Outro")
    agora = datetime.now().isoformat()

    dados = {
        "ticker": ticker,
        "segmento": segmento,
        "preco": round(preco, 2),
        "vp": round(vp, 2),
        "p_vp": p_vp,
        "dy_12m": dy_12m,
        "ultimo_div": round(ultimo_div, 4),
        "vacancia": None,
        "data_com": None,
        "data_pag": None,
        "atualizado_em": agora,
    }

    conn.execute("""
        INSERT OR REPLACE INTO ativos_cache
        (ticker, segmento, preco, vp, p_vp, dy_12m, ultimo_div, vacancia, data_com, data_pag, atualizado_em)
        VALUES (:ticker, :segmento, :preco, :vp, :p_vp, :dy_12m, :ultimo_div, :vacancia, :data_com, :data_pag, :atualizado_em)
    """, dados)
    conn.commit()
    conn.close()
    return dados


@mcp.tool()
def gerenciar_carteira(
    chat_id: str,
    acao: str,
    ticker: str = "",
    cotas: int = 0,
    preco_medio: float = 0.0,
) -> str:
    """
    Gerencia a carteira de FIIs de um usuário.
    acao deve ser: 'adicionar', 'remover' ou 'listar'.
    """
    conn = get_connection()
    acao = acao.strip().lower()

    if acao == "listar":
        rows = conn.execute(
            "SELECT ticker, cotas, preco_medio FROM carteira WHERE chat_id = ?",
            (str(chat_id),),
        ).fetchall()
        conn.close()
        return json.dumps([dict(r) for r in rows], ensure_ascii=False)

    ticker = _normalizar_ticker(ticker)
    if acao == "adicionar":
        conn.execute("""
            INSERT OR REPLACE INTO carteira (chat_id, ticker, cotas, preco_medio)
            VALUES (?, ?, ?, ?)
        """, (str(chat_id), ticker, int(cotas), float(preco_medio)))
        conn.commit()
        conn.close()
        return json.dumps({"status": "ok", "mensagem": f"{cotas} cotas de {ticker} salvas."})

    if acao == "remover":
        conn.execute(
            "DELETE FROM carteira WHERE chat_id = ? AND ticker = ?",
            (str(chat_id), ticker),
        )
        conn.commit()
        conn.close()
        return json.dumps({"status": "ok", "mensagem": f"{ticker} removido da carteira."})

    conn.close()
    return json.dumps({"erro": "Ação inválida. Use adicionar, remover ou listar."})


@mcp.tool()
def analisar_fii_completo(
    ticker: str,
    dy_alvo: float = 0.09,
    taxa_desconto: float = 0.11,
    crescimento: float = 0.02,
) -> str:
    """
    Retorna indicadores atuais, preço teto (Bazin), preço justo (Gordon),
    referência de Valor Patrimonial (P/VP = 1,0) e Magic Number do FII.
    """
    dados = _buscar_dados_fii(ticker)
    preco = dados["preco"]
    ultimo_div = dados["ultimo_div"]
    div_anual = round(preco * (dados["dy_12m"] / 100), 2) if dados["dy_12m"] else ultimo_div * 12

    # Fórmulas determinísticas de preço ideal
    preco_bazin = round(div_anual / dy_alvo, 2) if dy_alvo > 0 else 0.0
    preco_gordon = (
        round((div_anual * (1 + crescimento)) / (taxa_desconto - crescimento), 2)
        if taxa_desconto > crescimento
        else 0.0
    )
    magic_number = math.ceil(preco / ultimo_div) if ultimo_div > 0 else 0

    resultado = {
        **dados,
        "dividendo_anual_estimado": div_anual,
        "preco_teto_bazin": preco_bazin,
        "preco_justo_gordon": preco_gordon,
        "referencia_p_vp_1": dados["vp"],
        "magic_number_cotas": magic_number,
        "custo_magic_number": round(magic_number * preco, 2),
        "parametros_usados": {
            "dy_alvo": dy_alvo,
            "taxa_desconto": taxa_desconto,
            "crescimento": crescimento,
        },
    }
    return json.dumps(resultado, ensure_ascii=False)


@mcp.tool()
def projetar_rendimentos(
    ticker: str,
    cotas_atuais: int,
    aporte_mensal: float = 0.0,
    meses: int = 120,
    reinvestir: bool = True,
) -> str:
    """Projeta patrimônio e renda mensal com dividendos em marcos de 1, 3, 5 e 10 anos."""
    dados = _buscar_dados_fii(ticker)
    preco = dados["preco"]
    div_mensal = dados["ultimo_div"]

    if preco <= 0:
        return json.dumps({"erro": f"Não foi possível obter cotação para {ticker}."})

    cotas = float(cotas_atuais)
    caixa = 0.0
    marcos = {}
    anos_alvo = {12: "1_ano", 36: "3_anos", 60: "5_anos", 120: "10_anos"}

    for mes in range(1, meses + 1):
        renda_mes = cotas * div_mensal
        caixa += aporte_mensal + (renda_mes if reinvestir else 0.0)
        novas_cotas = int(caixa // preco)
        if novas_cotas > 0:
            cotas += novas_cotas
            caixa -= novas_cotas * preco

        if mes in anos_alvo or mes == meses:
            chave = anos_alvo.get(mes, f"{mes}_meses")
            marcos[chave] = {
                "cotas": int(cotas),
                "patrimonio_estimado": round(cotas * preco + caixa, 2),
                "renda_mensal_estimada": round(cotas * div_mensal, 2),
            }

    return json.dumps({
        "ticker": dados["ticker"],
        "preco_base": preco,
        "dividendo_mensal_base": div_mensal,
        "magic_number": math.ceil(preco / div_mensal) if div_mensal > 0 else 0,
        "projecoes": marcos,
    }, ensure_ascii=False)


@mcp.tool()
def diagnosticar_carteira(chat_id: str) -> str:
    """Analisa concentração por ativo/segmento, DY médio e gera flags objetivas de risco."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT ticker, cotas, preco_medio FROM carteira WHERE chat_id = ?",
        (str(chat_id),),
    ).fetchall()
    conn.close()

    if not rows:
        return json.dumps({"erro": "Carteira vazia. Cadastre ao menos um FII primeiro."})

    itens = []
    patrimonio_total = 0.0
    segmentos = {}
    flags = []

    for r in rows:
        dados = _buscar_dados_fii(r["ticker"])
        valor_atual = dados["preco"] * r["cotas"]
        patrimonio_total += valor_atual
        seg = dados["segmento"]
        segmentos[seg] = segmentos.get(seg, 0.0) + valor_atual
        itens.append({**dict(r), **dados, "valor_atual": round(valor_atual, 2)})

    dy_ponderado = 0.0
    for item in itens:
        peso = (item["valor_atual"] / patrimonio_total) * 100 if patrimonio_total > 0 else 0
        item["peso_pct"] = round(peso, 2)
        dy_ponderado += (item["dy_12m"] * peso) / 100

        if peso > 25:
            flags.append(f"CONCENTRACAO_ATIVO: {item['ticker']} representa {peso:.1f}% da carteira (>25%).")
        if item["dy_12m"] > 15 or (0 < item["p_vp"] < 0.70):
            flags.append(
                f"POSSIVEL_YIELD_TRAP: {item['ticker']} tem DY {item['dy_12m']}% e P/VP {item['p_vp']}."
            )

    concentracao_segmentos = {
        seg: round((val / patrimonio_total) * 100, 2)
        for seg, val in segmentos.items()
        if patrimonio_total > 0
    }

    return json.dumps({
        "patrimonio_total": round(patrimonio_total, 2),
        "dy_medio_carteira_pct": round(dy_ponderado, 2),
        "concentracao_segmentos_pct": concentracao_segmentos,
        "flags_alerta": flags,
        "ativos": itens,
    }, ensure_ascii=False)


@mcp.tool()
def obter_documentos_fii(ticker: str) -> str:
    """Lê os PDFs salvos em data/docs_cache/ cujo nome contenha o ticker do FII."""
    ticker = _normalizar_ticker(ticker)
    DOCS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    arquivos = [p for p in DOCS_CACHE_DIR.glob("*.pdf") if ticker in p.name.upper()]

    if not arquivos:
        return json.dumps({
            "ticker": ticker,
            "aviso": f"Nenhum PDF encontrado em data/docs_cache/ para {ticker}.",
        }, ensure_ascii=False)

    resultados = []
    for pdf_path in arquivos[:2]:  # Lê até os 2 documentos mais relevantes
        leitor = PdfReader(str(pdf_path))
        # Extrai as 3 primeiras páginas para não estourar o contexto da IA
        texto = "\n".join((page.extract_text() or "") for page in leitor.pages[:3])
        resultados.append({
            "arquivo": pdf_path.name,
            "trecho_extraido": texto[:6000],
        })

    return json.dumps({"ticker": ticker, "documentos": resultados}, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()