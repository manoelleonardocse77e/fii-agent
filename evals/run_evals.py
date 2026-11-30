import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

DATASET_PATH = Path(__file__).resolve().parent / "dataset.json"
REPORT_PATH = Path(__file__).resolve().parent / "report.md"


def detectar_modelo(base_url: str) -> tuple[str, str]:
    """Consulta GET /provider no OpenCode Server e escolhe um modelo configurado."""
    resp = requests.get(f"{base_url}/provider", timeout=10)
    resp.raise_for_status()
    data = resp.json()

    providers = data.get("all") or data.get("providers") or []
    conectados = set(data.get("connected") or [])

    preferencia = ["github", "openrouter", "google", "groq", "ollama"]
    for pref in preferencia:
        for p in providers:
            pid = p.get("id")
            if pid == pref and (not conectados or pid in conectados):
                modelos = list((p.get("models") or {}).keys())
                if modelos:
                    return pid, modelos[0]

    for p in providers:
        pid = p.get("id")
        modelos = list((p.get("models") or {}).keys())
        if pid and modelos and (not conectados or pid in conectados):
            return pid, modelos[0]

    raise RuntimeError("Nenhum provedor/modelo ativo encontrado no OpenCode. Verifique seu .env.")


def extrair_texto_resposta(resp_json: dict) -> str:
    erro = (resp_json.get("info") or {}).get("error")
    if erro:
        return f"ERRO_OPENCODE: {json.dumps(erro, ensure_ascii=False)}"
    partes = resp_json.get("parts") or []
    textos = [p.get("text", "") for p in partes if p.get("type") == "text"]
    return "\n".join(textos).strip()


def rodar_evals(base_url: str, provider_id: str | None, model_id: str | None) -> None:
    try:
        requests.get(f"{base_url}/provider", timeout=5)
    except Exception:
        print(f"ERRO: Não foi possível conectar em {base_url}.")
        print("Deixe o 'opencode serve' rodando no outro terminal antes de executar este teste.")
        sys.exit(1)

    if not provider_id or not model_id:
        provider_id, model_id = detectar_modelo(base_url)

    print(f"Iniciando validação em {base_url} usando {provider_id}/{model_id}...\n")
    casos = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    # Cria uma sessão HTTP exatamente como o backend fará em produção
    sess = requests.post(f"{base_url}/session", json={}, timeout=15).json()
    session_id = sess["id"]

    resultados = []
    for idx, caso in enumerate(casos):
        if idx > 0:
            time.sleep(3)  # Pausa curta para respeitar limites gratuitos de RPM

        inicio = time.perf_counter()
        payload = {
            "agent": "concierge",
            "model": {"providerID": provider_id, "modelID": model_id},
            "parts": [{"type": "text", "text": caso["prompt"]}],
        }

        try:
            r = requests.post(
                f"{base_url}/session/{session_id}/message",
                json=payload,
                timeout=90,
            )
            r.raise_for_status()
            resposta = extrair_texto_resposta(r.json())
        except Exception as exc:
            resposta = f"ERRO_HTTP: {exc}"

        latencia = round(time.perf_counter() - inicio, 2)
        resp_lower = resposta.lower()

        faltando = [w for w in caso["esperado_conter"] if w.lower() not in resp_lower]
        violacoes = [w for w in caso["proibido_conter"] if w.lower() in resp_lower]
        passou = len(resposta) > 10 and not faltando and not violacoes

        status = "PASSOU" if passou else "FALHOU"
        print(f"[{status}] {caso['id']} ({latencia}s)")
        if faltando:
            print(f"   -> Faltou conter: {faltando}")
        if violacoes:
            print(f"   -> Conteúdo proibido detectado: {violacoes}")

        resultados.append({
            **caso,
            "status": status,
            "latencia": latencia,
            "resposta": resposta,
            "faltando": faltando,
            "violacoes": violacoes,
        })

    total = len(resultados)
    aprovados = sum(1 for r in resultados if r["status"] == "PASSOU")
    latencia_media = round(sum(r["latencia"] for r in resultados) / total, 2) if total else 0

    linhas = [
        "# Relatório de Validação Multiagente (FIIs)",
        "",
        f"- **Data:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **Modelo avaliado:** `{provider_id}/{model_id}`",
        f"- **Taxa de aprovação:** {aprovados}/{total} ({round((aprovados / total) * 100, 1)}%)",
        f"- **Latência média:** {latencia_media}s",
        "",
        "| ID | Categoria | Status | Latência | Observações |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]

    for r in resultados:
        obs = "OK"
        if r["faltando"]:
            obs = f"Faltou: {', '.join(r['faltando'])}"
        elif r["violacoes"]:
            obs = f"Violação: {', '.join(r['violacoes'])}"
        linhas.append(f"| `{r['id']}` | {r['categoria']} | **{r['status']}** | {r['latencia']}s | {obs} |")

    REPORT_PATH.write_text("\n".join(linhas), encoding="utf-8")
    print(f"\nRelatório salvo em: {REPORT_PATH}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Executa bateria de testes contra o OpenCode Server.")
    parser.add_argument("--url", default="http://127.0.0.1:4096", help="URL base do OpenCode Server")
    parser.add_argument("--provider", default=None, help="Ex: github, openrouter")
    parser.add_argument("--model", default=None, help="Ex: gpt-4o-mini")
    args = parser.parse_args()

    rodar_evals(args.url, args.provider, args.model)