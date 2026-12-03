import json
import math
import re
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from pypdf import PdfReader

from brapi_client import consultar_fii_brapi
from database import (
    adicionar_ativo,
    init_db,
    listar_carteira,
    remover_ativo,
)

init_db()

mcp = FastMCP("fii-mcp-server")

DOCS_CACHE_DIR = (
    Path(__file__).resolve().parent.parent / "data" / "docs_cache"
)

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
    """Normaliza o ticker recebido."""

    if not isinstance(ticker, str):
        raise ValueError("O ticker precisa ser um texto.")

    return ticker.strip().upper().replace(".SA", "")


def _validar_ticker(ticker: str) -> bool:
    """Valida o formato padrão de ticker de FII."""

    return bool(re.fullmatch(r"[A-Z]{4}11", ticker))


def _buscar_dados_fii(ticker: str) -> dict:
    """
    Consulta os dados do FII diretamente na Brapi.

    Não utiliza cache SQLite nem cria arquivos locais.
    """

    ticker = _normalizar_ticker(ticker)

    if not _validar_ticker(ticker):
        raise ValueError(f"Ticker inválido: {ticker}")

    try:
        return consultar_fii_brapi(ticker)

    except Exception as exc:
        print(
            f"[fii_mcp] Falha ao consultar Brapi para {ticker}: {exc}",
            file=sys.stderr,
        )
        raise


def obter_cotacao_e_variacao(ticker: str) -> tuple[float, float]:
    """
    Retorna (preco_atual, variacao_dia_pct) via Brapi.

    Mantida para compatibilidade com o Worker de Alertas.
    """

    dados = consultar_fii_brapi(ticker)

    return (
        dados["preco"],
        dados.get("variacao_dia_pct", 0.0),
    )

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

    Ações disponíveis:
    - listar: consulta os ativos cadastrados.
    - adicionar: cadastra ou atualiza um ativo.
    - remover: remove um ativo da carteira.

    O chat_id identifica o usuário pelo Telegram.
    """

    acao = acao.strip().lower()

    try:
        if acao == "listar":
            ativos = listar_carteira(chat_id)

            return json.dumps(
                ativos,
                ensure_ascii=False,
            )

        ticker = _normalizar_ticker(ticker)

        if not _validar_ticker(ticker):
            return json.dumps(
                {"erro": f"Ticker inválido: {ticker}. Use o formato ABCD11."},
                ensure_ascii=False,
            )

        if acao == "adicionar":

            if cotas <= 0:
                return json.dumps(
                    {"erro": "A quantidade de cotas deve ser maior que zero."},
                    ensure_ascii=False,
                )

            if preco_medio < 0:
                return json.dumps(
                    {"erro": "O preço médio não pode ser negativo."},
                    ensure_ascii=False,
                )

            ativo = adicionar_ativo(
                chat_id=chat_id,
                ticker=ticker,
                cotas=cotas,
                preco_medio=preco_medio,
            )

            return json.dumps(
                {
                    "status": "ok",
                    "mensagem": (
                        f"{ativo['cotas']} cotas de {ticker} "
                        "salvas na carteira."
                    ),
                    "ativo": ativo,
                },
                ensure_ascii=False,
            )

        if acao == "remover":

            removido = remover_ativo(
                chat_id=chat_id,
                ticker=ticker,
            )

            if not removido:
                return json.dumps(
                    {
                        "status": "nao_encontrado",
                        "mensagem": (
                            f"{ticker} não foi encontrado na carteira."
                        ),
                    },
                    ensure_ascii=False,
                )

            return json.dumps(
                {
                    "status": "ok",
                    "mensagem": f"{ticker} removido da carteira.",
                },
                ensure_ascii=False,
            )

        return json.dumps(
            {
                "erro": "Ação inválida. Use adicionar, remover ou listar."
            },
            ensure_ascii=False,
        )

    except Exception as exc:
        return json.dumps(
            {
                "erro": f"Falha ao gerenciar carteira: {str(exc)}"
            },
            ensure_ascii=False,
        )
        
@mcp.tool()
def analisar_fii_completo(
    ticker: str,
    dy_alvo: float = 0.09,
    taxa_desconto: float = 0.11,
    crescimento: float = 0.02,
) -> str:
    """
    Retorna indicadores atuais, preço teto (Bazin),
    preço justo (Gordon), referência de Valor Patrimonial
    (P/VP = 1,0) e Magic Number do FII.
    """

    try:
        dados = _buscar_dados_fii(ticker)

        preco = dados["preco"]
        ultimo_div = dados["ultimo_div"]

        div_anual = (
            round(preco * (dados["dy_12m"] / 100), 2)
            if dados["dy_12m"]
            else ultimo_div * 12
        )

        # Fórmula de Bazin
        preco_bazin = (
            round(div_anual / dy_alvo, 2)
            if dy_alvo > 0
            else 0.0
        )

        # Fórmula de Gordon
        preco_gordon = (
            round(
                (div_anual * (1 + crescimento))
                / (taxa_desconto - crescimento),
                2,
            )
            if taxa_desconto > crescimento
            else 0.0
        )

        # Magic Number
        magic_number = (
            math.ceil(preco / ultimo_div)
            if ultimo_div > 0
            else 0
        )

        resultado = {
            **dados,
            "dividendo_anual_estimado": div_anual,
            "preco_teto_bazin": preco_bazin,
            "preco_justo_gordon": preco_gordon,
            "referencia_p_vp_1": dados["vp"],
            "magic_number_cotas": magic_number,
            "custo_magic_number": round(
                magic_number * preco,
                2,
            ),
            "parametros_usados": {
                "dy_alvo": dy_alvo,
                "taxa_desconto": taxa_desconto,
                "crescimento": crescimento,
            },
        }

        return json.dumps(
            resultado,
            ensure_ascii=False,
        )

    except Exception as exc:
        return json.dumps(
            {"erro": str(exc)},
            ensure_ascii=False,
        )

@mcp.tool()
def projetar_rendimentos(
    ticker: str,
    cotas_atuais: int,
    aporte_mensal: float = 0.0,
    meses: int = 120,
    reinvestir: bool = True,
) -> str:
    """
    Projeta patrimônio e renda mensal com dividendos.

    Retorna projeções de 1, 3, 5 e 10 anos,
    conforme o período solicitado.
    """

    try:
        if cotas_atuais < 0:
            return json.dumps(
                {"erro": "A quantidade de cotas não pode ser negativa."}
            )

        if aporte_mensal < 0:
            return json.dumps(
                {"erro": "O aporte mensal não pode ser negativo."}
            )

        if meses <= 0:
            return json.dumps(
                {"erro": "O período precisa ser maior que zero."}
            )

        dados = _buscar_dados_fii(ticker)

        preco = dados["preco"]
        div_mensal = dados["ultimo_div"]

        if preco <= 0:
            return json.dumps(
                {
                    "erro": (
                        f"Não foi possível obter cotação para {ticker}."
                    )
                },
                ensure_ascii=False,
            )

        cotas = float(cotas_atuais)
        caixa = 0.0
        marcos = {}

        anos_alvo = {
            12: "1_ano",
            36: "3_anos",
            60: "5_anos",
            120: "10_anos",
        }

        for mes in range(1, meses + 1):

            renda_mes = cotas * div_mensal

            caixa += aporte_mensal + (
                renda_mes if reinvestir else 0.0
            )

            novas_cotas = int(caixa // preco)

            if novas_cotas > 0:
                cotas += novas_cotas
                caixa -= novas_cotas * preco

            if mes in anos_alvo or mes == meses:

                chave = anos_alvo.get(
                    mes,
                    f"{mes}_meses",
                )

                marcos[chave] = {
                    "cotas": int(cotas),
                    "patrimonio_estimado": round(
                        cotas * preco + caixa,
                        2,
                    ),
                    "renda_mensal_estimada": round(
                        cotas * div_mensal,
                        2,
                    ),
                }

        resultado = {
            "ticker": dados["ticker"],
            "preco_base": preco,
            "dividendo_mensal_base": div_mensal,
            "magic_number": (
                math.ceil(preco / div_mensal)
                if div_mensal > 0
                else 0
            ),
            "projecoes": marcos,
        }

        return json.dumps(
            resultado,
            ensure_ascii=False,
        )

    except Exception as exc:
        return json.dumps(
            {"erro": str(exc)},
            ensure_ascii=False,
        )

@mcp.tool()
def diagnosticar_carteira(chat_id: str) -> str:
    """
    Analisa concentração por ativo e segmento,
    DY médio ponderado e possíveis riscos da carteira.
    """

    try:
        rows = listar_carteira(chat_id)

        if not rows:
            return json.dumps(
                {
                    "erro": (
                        "Carteira vazia. "
                        "Cadastre ao menos um FII primeiro."
                    )
                },
                ensure_ascii=False,
            )

        itens = []
        patrimonio_total = 0.0
        segmentos = {}
        flags = []

        for r in rows:

            dados = _buscar_dados_fii(r["ticker"])

            cotas = int(r["cotas"])

            valor_atual = dados["preco"] * cotas

            patrimonio_total += valor_atual

            seg = (
                dados.get("segmento")
                or SEGMENTOS_CONHECIDOS.get(
                    r["ticker"],
                    "Outro",
                )
            )

            segmentos[seg] = (
                segmentos.get(seg, 0.0) + valor_atual
            )

            itens.append(
                {
                    **r,
                    **dados,
                    "valor_atual": round(valor_atual, 2),
                }
            )

        dy_ponderado = 0.0

        for item in itens:

            peso = (
                (item["valor_atual"] / patrimonio_total) * 100
                if patrimonio_total > 0
                else 0
            )

            item["peso_pct"] = round(peso, 2)

            dy_ponderado += (
                item["dy_12m"] * peso
            ) / 100

            if peso > 25:
                flags.append(
                    f"CONCENTRACAO_ATIVO: {item['ticker']} "
                    f"representa {peso:.1f}% da carteira (>25%)."
                )

            if (
                item["dy_12m"] > 15
                or (
                    0 < item["p_vp"] < 0.70
                )
            ):
                flags.append(
                    f"POSSIVEL_YIELD_TRAP: {item['ticker']} "
                    f"tem DY {item['dy_12m']}% "
                    f"e P/VP {item['p_vp']}."
                )

        concentracao_segmentos = {
            seg: round(
                (valor / patrimonio_total) * 100,
                2,
            )
            for seg, valor in segmentos.items()
            if patrimonio_total > 0
        }

        # Alerta de concentração por segmento.
        for segmento, peso in concentracao_segmentos.items():
            if peso > 40:
                flags.append(
                    f"CONCENTRACAO_SEGMENTO: {segmento} "
                    f"representa {peso:.1f}% da carteira (>40%)."
                )

        # Alerta de diversificação.
        if len(itens) < 4:
            flags.append(
                "BAIXA_DIVERSIFICACAO: carteira possui "
                f"apenas {len(itens)} ativo(s), menos de 4."
            )

        resultado = {
            "patrimonio_total": round(
                patrimonio_total,
                2,
            ),
            "dy_medio_carteira_pct": round(
                dy_ponderado,
                2,
            ),
            "concentracao_segmentos_pct": (
                concentracao_segmentos
            ),
            "flags_alerta": flags,
            "ativos": itens,
        }

        return json.dumps(
            resultado,
            ensure_ascii=False,
        )

    except Exception as exc:
        return json.dumps(
            {
                "erro": f"Falha ao diagnosticar carteira: {str(exc)}"
            },
            ensure_ascii=False,
        )

@mcp.tool()
def obter_documentos_fii(ticker: str) -> str:
    """
    Lê PDFs salvos em data/docs_cache/
    cujo nome contenha o ticker do FII.
    """

    try:
        ticker = _normalizar_ticker(ticker)

        if not _validar_ticker(ticker):
            return json.dumps(
                {"erro": f"Ticker inválido: {ticker}"},
                ensure_ascii=False,
            )

        DOCS_CACHE_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

        arquivos = [
            p
            for p in DOCS_CACHE_DIR.glob("*.pdf")
            if ticker in p.name.upper()
        ]

        if not arquivos:
            return json.dumps(
                {
                    "ticker": ticker,
                    "aviso": (
                        f"Nenhum PDF encontrado em "
                        f"data/docs_cache/ para {ticker}."
                    ),
                },
                ensure_ascii=False,
            )

        resultados = []

        for pdf_path in arquivos[:2]:

            leitor = PdfReader(str(pdf_path))

            texto = "\n".join(
                (
                    page.extract_text() or ""
                )
                for page in leitor.pages[:3]
            )

            resultados.append(
                {
                    "arquivo": pdf_path.name,
                    "trecho_extraido": texto[:6000],
                }
            )

        return json.dumps(
            {
                "ticker": ticker,
                "documentos": resultados,
            },
            ensure_ascii=False,
        )

    except Exception as exc:
        return json.dumps(
            {"erro": str(exc)},
            ensure_ascii=False,
        )

if __name__ == "__main__":
    mcp.run()