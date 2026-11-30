import os
import sys
from datetime import date, datetime
from pathlib import Path

import requests
from apscheduler.schedulers.blocking import BlockingScheduler
from dotenv import load_dotenv
from pypdf import PdfReader

# Aponta para a raiz do projeto (fii-bot) e reutiliza os módulos da Etapa 1
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.append(str(ROOT_DIR / "mcp-fii-server"))

import server as mcp_server
from database import get_connection, init_db

load_dotenv(ROOT_DIR / ".env")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
OPENCODE_URL = os.getenv("OPENCODE_URL", "http://127.0.0.1:4096").strip()
DOCS_CACHE_DIR = ROOT_DIR / "data" / "docs_cache"


def enviar_telegram(chat_id: str, mensagem: str) -> None:
    """Envia mensagem via Telegram se o token existir; caso contrário, imprime no terminal."""
    print(f"\n[ALERTA -> chat_id={chat_id}]\n{mensagem}\n" + "-" * 50)

    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN.startswith("cole_"):
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        requests.post(
            url,
            json={"chat_id": chat_id, "text": mensagem, "parse_mode": "Markdown"},
            timeout=10,
        )
    except Exception as e:
        print(f"Aviso: falha ao enviar ao Telegram ({e}).")


def ja_enviado(chave_unica: str) -> bool:
    conn = get_connection()
    row = conn.execute(
        "SELECT 1 FROM alertas_enviados WHERE chave_unica = ?", (chave_unica,)
    ).fetchone()
    conn.close()
    return row is not None


def registrar_envio(chave_unica: str) -> None:
    conn = get_connection()
    conn.execute(
        "INSERT OR IGNORE INTO alertas_enviados (chave_unica, enviado_em) VALUES (?, ?)",
        (chave_unica, datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()


def _variacao_diaria_pct(ticker: str) -> tuple[float, float]:
    """Retorna (preco_atual, variacao_percentual_no_dia) via Brapi."""
    if hasattr(mcp_server, "obter_cotacao_e_variacao"):
        try:
            return mcp_server.obter_cotacao_e_variacao(ticker)
        except Exception:
            pass
    dados = mcp_server._buscar_dados_fii(ticker)
    return dados["preco"], float(dados.get("variacao_dia_pct") or 0.0)


def verificar_precos() -> None:
    """Job 1 (Custo zero de IA): vigia variação diária (>= 3%) e preços-alvo."""
    conn = get_connection()
    configs = conn.execute("SELECT * FROM alertas_config").fetchall()
    conn.close()

    hoje_str = date.today().isoformat()

    for cfg in configs:
        ticker = cfg["ticker"].upper()
        chat_id = cfg["chat_id"]
        limite_pct = float(cfg["variacao_pct"] or 3.0)
        preco_atual, var_pct = _variacao_diaria_pct(ticker)

        if preco_atual <= 0:
            continue

        if abs(var_pct) >= limite_pct:
            chave = f"var_{chat_id}_{ticker}_{hoje_str}"
            if not ja_enviado(chave):
                direcao = "subiu" if var_pct > 0 else "caiu"
                msg = (
                    f"📉 *Alerta de Oscilação — {ticker}*\n"
                    f"O fundo {direcao} *{var_pct:+.2f}%* hoje e está cotado a *R$ {preco_atual:.2f}*.\n"
                    f"_Fonte: Brapi ({hoje_str})_"
                )
                enviar_telegram(chat_id, msg)
                registrar_envio(chave)

        alvo_baixa = cfg["preco_alvo_baixa"]
        if alvo_baixa and preco_atual <= float(alvo_baixa):
            chave = f"alvo_baixa_{chat_id}_{ticker}_{hoje_str}"
            if not ja_enviado(chave):
                msg = (
                    f"🎯 *Preço-Alvo Atingido — {ticker}*\n"
                    f"Cotação atual: *R$ {preco_atual:.2f}* (seu alvo: R$ {alvo_baixa:.2f})."
                )
                enviar_telegram(chat_id, msg)
                registrar_envio(chave)


def verificar_dividendos() -> None:
    """Job 2 (Custo zero de IA): avisa sobre Data Com e Data de Pagamento dos FIIs na carteira."""
    conn = get_connection()
    carteira = conn.execute("SELECT * FROM carteira").fetchall()
    conn.close()

    hoje_str = date.today().isoformat()

    for item in carteira:
        ticker = item["ticker"].upper()
        chat_id = item["chat_id"]
        cotas = int(item["cotas"])
        dados = mcp_server._buscar_dados_fii(ticker)

        if dados.get("data_com") == hoje_str or dados.get("data_pag") == hoje_str:
            chave = f"div_{chat_id}_{ticker}_{hoje_str}"
            if not ja_enviado(chave):
                total_receber = round(cotas * float(dados["ultimo_div"]), 2)
                evento = "Data de Pagamento" if dados.get("data_pag") == hoje_str else "Data Com"
                msg = (
                    f"💰 *Agenda de Proventos ({evento}) — {ticker}*\n"
                    f"Dividendo por cota: *R$ {dados['ultimo_div']:.2f}*\n"
                    f"Suas {cotas} cotas geram: *R$ {total_receber:.2f}*"
                )
                enviar_telegram(chat_id, msg)
                registrar_envio(chave)


def _resumir_pdf_via_opencode(nome_arquivo: str, texto_pdf: str) -> str:
    """Pede resumo ao OpenCode Server; se estiver offline, usa fallback local."""
    try:
        sess = requests.post(f"{OPENCODE_URL}/session", json={}, timeout=5).json()
        session_id = sess.get("id")
        if session_id:
            prompt = (
                f"Resuma em 3 bullets curtos para Telegram o documento {nome_arquivo}:\n\n"
                f"{texto_pdf[:4000]}"
            )
            resp = requests.post(
                f"{OPENCODE_URL}/session/{session_id}/message",
                json={"agent": "doc-monitor", "parts": [{"type": "text", "text": prompt}]},
                timeout=30,
            ).json()
            partes = resp.get("parts", [])
            texto_ia = "\n".join(p.get("text", "") for p in partes if p.get("type") == "text").strip()
            if texto_ia:
                return texto_ia
    except Exception:
        pass

    linhas = [l.strip() for l in texto_pdf.splitlines() if len(l.strip()) > 25][:3]
    bullets = "\n".join(f"• {l[:140]}..." for l in linhas) or "• Documento disponível na pasta local."
    return f"(Resumo automático local — OpenCode offline)\n{bullets}"


def verificar_novos_documentos() -> None:
    """Job 3: detecta novos PDFs em data/docs_cache/ e notifica os cotistas."""
    DOCS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    pdfs = list(DOCS_CACHE_DIR.glob("*.pdf"))
    if not pdfs:
        return

    conn = get_connection()
    usuarios = conn.execute("SELECT DISTINCT chat_id, ticker FROM carteira").fetchall()
    conn.close()

    for pdf_path in pdfs:
        nome_upper = pdf_path.name.upper()
        for u in usuarios:
            ticker = u["ticker"].upper()
            chat_id = u["chat_id"]
            if ticker in nome_upper:
                chave = f"doc_{chat_id}_{pdf_path.name}"
                if not ja_enviado(chave):
                    leitor = PdfReader(str(pdf_path))
                    texto = "\n".join((p.extract_text() or "") for p in leitor.pages[:2])
                    resumo = _resumir_pdf_via_opencode(pdf_path.name, texto)
                    msg = (
                        f"📄 *Novo Documento Detectado — {ticker}*\n"
                        f"Arquivo: `{pdf_path.name}`\n\n{resumo}\n\n"
                        f"_Aviso: caráter exclusivamente educacional._"
                    )
                    enviar_telegram(chat_id, msg)
                    registrar_envio(chave)


def simular_alertas(chat_id: str = "teste_123") -> None:
    """Dispara 3 alertas de demonstração na hora."""
    dados = mcp_server._buscar_dados_fii("HGLG11")
    preco_simulado = round(dados["preco"] * 0.962, 2)
    div_total = round(10 * dados["ultimo_div"], 2)

    enviar_telegram(
        chat_id,
        f"📉 *[SIMULAÇÃO] Alerta de Queda — HGLG11*\n"
        f"O fundo caiu *-3.80%* hoje e está cotado a *R$ {preco_simulado:.2f}* "
        f"(abaixo do seu preço-alvo de R$ 148,00).",
    )
    enviar_telegram(
        chat_id,
        f"💰 *[SIMULAÇÃO] Dividendo a Receber — HGLG11*\n"
        f"Hoje é Data de Pagamento ({dados.get('data_pag') or 'simulada'})! "
        f"Suas 10 cotas rendem *R$ {div_total:.2f}* (R$ {dados['ultimo_div']:.2f}/cota).",
    )
    enviar_telegram(
        chat_id,
        f"📄 *[SIMULAÇÃO] Novo Fato Relevante — HGLG11*\n"
        f"• Aquisição de galpão logístico concluída sem nova emissão.\n"
        f"• Vacância física permanece controlada.\n"
        f"• Sem impacto negativo imediato na distribuição mensal.\n"
        f"_Aviso: caráter exclusivamente educacional._",
    )


if __name__ == "__main__":
    init_db()

    if "--simular" in sys.argv:
        print("Executando simulação imediata de alertas...")
        simular_alertas()
        sys.exit(0)

    scheduler = BlockingScheduler()
    scheduler.add_job(verificar_precos, "interval", minutes=15, id="job_precos")
    scheduler.add_job(verificar_dividendos, "cron", hour=8, minute=0, id="job_dividendos")
    scheduler.add_job(verificar_novos_documentos, "interval", minutes=10, id="job_docs")

    print("Worker de alertas iniciado! Pressione Ctrl+C para encerrar.")
    verificar_precos()
    verificar_novos_documentos()
    scheduler.start()