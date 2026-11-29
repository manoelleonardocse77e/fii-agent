import sqlite3
from pathlib import Path

# Caminho fixo para o arquivo data/fiis.db na raiz do projeto
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "fiis.db"


def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row  # Permite acessar colunas pelo nome
    return conn


def init_db():
    conn = get_connection()
    cur = conn.cursor()

    # 1. Guarda quantas cotas cada usuário do Telegram possui
    cur.execute("""
        CREATE TABLE IF NOT EXISTS carteira (
            chat_id TEXT NOT NULL,
            ticker TEXT NOT NULL,
            cotas INTEGER NOT NULL,
            preco_medio REAL NOT NULL,
            PRIMARY KEY (chat_id, ticker)
        )
    """)

    # 2. Guarda os preços-alvo que o usuário quer monitorar
    cur.execute("""
        CREATE TABLE IF NOT EXISTS alertas_config (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT NOT NULL,
            ticker TEXT NOT NULL,
            preco_alvo_alta REAL,
            preco_alvo_baixa REAL,
            variacao_pct REAL DEFAULT 3.0
        )
    """)

    # 3. Cache local dos dados do FII (evita consultar a internet toda hora)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ativos_cache (
            ticker TEXT PRIMARY KEY,
            segmento TEXT,
            preco REAL,
            vp REAL,
            p_vp REAL,
            dy_12m REAL,
            ultimo_div REAL,
            vacancia REAL,
            data_com TEXT,
            data_pag TEXT,
            atualizado_em TEXT
        )
    """)

    # 4. Evita que o bot mande o mesmo alerta repetido para o usuário
    cur.execute("""
        CREATE TABLE IF NOT EXISTS alertas_enviados (
            chave_unica TEXT PRIMARY KEY,
            enviado_em TEXT NOT NULL
        )
    """)

    conn.commit()
    conn.close()


if __name__ == "__main__":
    init_db()
    print(f"Banco criado com sucesso em: {DB_PATH}")