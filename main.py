from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.parse
import sqlite3
import csv
import io
import os
import base64
import hmac
import html
from datetime import date, datetime
from zoneinfo import ZoneInfo

DB_NAME = "database.db"
DATABASE_URL = os.environ.get("DATABASE_URL", "")
USA_POSTGRES = bool(DATABASE_URL)

if USA_POSTGRES:
    import psycopg2


class _CursorPG:
    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql, params=()):
        self._cur.execute(sql.replace("?", "%s"), params)
        return self

    def fetchall(self):
        return self._cur.fetchall()

    def fetchone(self):
        return self._cur.fetchone()


class _ConnPG:
    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return _CursorPG(self._conn.cursor())

    def commit(self):
        self._conn.commit()

    def close(self):
        self._conn.close()


def conectar():
    if USA_POSTGRES:
        return _ConnPG(psycopg2.connect(DATABASE_URL))
    return sqlite3.connect(DB_NAME)

# LOGIN DO PAINEL /admin
# Defina ADMIN_PASS como variável de ambiente na hospedagem (e, se quiser, ADMIN_USER).
# Se ADMIN_PASS não estiver definida, o painel fica bloqueado para todos.
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASS = os.environ.get("ADMIN_PASS", "")

STATUS_VALIDOS = ("Pendente", "Concluído", "Inválido")

# CONFIGURAÇÕES DO PIX
# A chave PIX NÃO fica no código: defina PIX_CHAVE como variável de ambiente no Render.
# (opcional: PIX_RECEBEDOR e PIX_CIDADE também podem ser definidas lá)
PIX_CHAVE = os.environ.get("PIX_CHAVE", "").strip()
PIX_RECEBEDOR = os.environ.get("PIX_RECEBEDOR", "Igreja Evento")
PIX_CIDADE = os.environ.get("PIX_CIDADE", "CURITIBA")


# VALORES DAS INSCRIÇÕES
VALOR_GERAL = 60.00
VALOR_STAFF = 45.00
VALOR_KIDS = 15.00

# PAGAMENTO
# Pagamento agendado pode ser feito até esta data (um dia antes do evento)
DATA_LIMITE_AGENDAMENTO = date(2027, 2, 5)
FUSO_LOCAL = ZoneInfo("America/Sao_Paulo")


def calcular_crc16(payload: str) -> str:
    crc = 0xFFFF
    for char in payload:
        crc ^= ord(char) << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = ((crc << 1) & 0xFFFF)
    return f"{crc:04X}"


def format_tlv(tag: str, value: str) -> str:
    length = len(value)
    return f"{tag}{length:02d}{value}"


def gerar_payload_pix(chave: str, nome: str, cidade: str, valor: float, txid: str = "INSCRICAO") -> str:
    chave = chave.strip()
    if "@" in chave:
        # Chave do tipo e-mail: usa exatamente como está (em minúsculas)
        chave_formatada = chave.lower()
    else:
        chave_limpa = "".join(filter(str.isdigit, chave))
        if len(chave_limpa) in [10, 11]:
            chave_formatada = f"+55{chave_limpa}"
        else:
            chave_formatada = chave

    payload = format_tlv("00", "01")
    payload += format_tlv("01", "11")

    gui = format_tlv("00", "br.gov.bcb.pix")
    chave_field = format_tlv("01", chave_formatada)
    payload += format_tlv("26", gui + chave_field)

    payload += format_tlv("52", "0000")
    payload += format_tlv("53", "986")
    payload += format_tlv("54", f"{valor:.2f}")
    payload += format_tlv("58", "BR")
    payload += format_tlv("59", nome[:25].upper())
    payload += format_tlv("60", cidade[:15].upper())

    txid_field = format_tlv("05", txid[:25])
    payload += format_tlv("62", txid_field)

    payload += "6304"
    crc = calcular_crc16(payload)
    return payload + crc


def coluna_existe(cursor, tabela, coluna):
    if USA_POSTGRES:
        cursor.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = ? AND column_name = ?",
            (tabela, coluna),
        )
        return cursor.fetchone() is not None
    cursor.execute(f"PRAGMA table_info({tabela})")
    return any(linha[1] == coluna for linha in cursor.fetchall())


def migrar_banco():
    """Adiciona as colunas de pagamento em bancos antigos e preenche a data das inscrições antigas
    com o dia em que foram feitas."""
    conn = conectar()
    cursor = conn.cursor()
    for coluna in ("modo_pagamento", "data_pagamento"):
        if not coluna_existe(cursor, "inscricoes", coluna):
            cursor.execute(f"ALTER TABLE inscricoes ADD COLUMN {coluna} TEXT")
    cursor.execute("SELECT id, data_registro FROM inscricoes WHERE data_pagamento IS NULL")
    for r_id, data_reg in cursor.fetchall():
        cursor.execute("UPDATE inscricoes SET data_pagamento = ? WHERE id = ?", (str(data_reg)[:10], r_id))
    conn.commit()
    conn.close()


def init_db():
    conn = conectar()
    cursor = conn.cursor()
    id_col = "SERIAL PRIMARY KEY" if USA_POSTGRES else "INTEGER PRIMARY KEY AUTOINCREMENT"
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS inscricoes (
            id {id_col},
            categoria TEXT NOT NULL,
            tipo TEXT NOT NULL,
            nome TEXT NOT NULL,
            idade INTEGER NOT NULL,
            telefone TEXT NOT NULL,
            igreja TEXT NOT NULL,
            responsavel_nome TEXT,
            responsavel_tel TEXT,
            status TEXT DEFAULT 'Pendente',
            data_registro TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()
    migrar_banco()


# HTML DO FORMULÁRIO GERAL (10+ anos)
HTML_FORM = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <link href="https://fonts.googleapis.com/css2?family=Montserrat:wght@700;800&display=swap" rel="stylesheet">
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>⛪</text></svg>">
    <title>INSCRIÇÃO CONF56</title>
    <style>
        :root { --primary: #ff7926; --primary-hover: #4c0082; --bg-color: #6500a4; --card-bg: #ffffff; --text-main: #3e005b; --text-muted: #3e005b; --border: #110064; --error: #dc2626; }
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Montserrat', sans-serif, "Segoe UI", Roboto, sans-serif; }
        body {background-color: var(--bg-color);background: linear-gradient(-135deg, #00d5ff 0%, #ff3700 30%, #4f0099 100%); background-size: 100% 100%;background-repeat: no-repeat;color: var(--text-main);padding: 16px;display: flex;justify-content: center;align-items: center;min-height: 100vh;margin: 0;overflow-y: auto;}
        img{width: 100%; max-width: 250px; height: auto; border-radius: 8px; object-fit: cover;}
        .Info{flex: 1.2;display: flex; flex-direction: column; text-align: center;}
        .container { width: 100%; max-width: 600px; background: var(--card-bg); padding: 14px; border-radius: 10px; box-shadow: 0 4px 12px rgba(0, 0, 0, 0.05); display: flex;justify-content: space-between;gap: 14px}
        .Logo{flex: 1; display: flex;justify-content: center;align-items: center;}
        .Info{flex: 1; min-width: none;}
        h2 { text-align: center; margin-bottom: 4px; font-size: 1.5rem;font-family: 'Montserrat', sans-serif; font-weight: 800;}
        .subtitle { text-align: center; color: var(--text-muted); font-size: 0.7rem; margin-bottom: 10px; }
        .form-group { margin-bottom: 8px; }
        label { display: block; margin-bottom: 2px; font-weight: 600; font-size: 0.75rem;}
        option:hover {background: #00d5ff;}
        input, select { color: #3e005b;width: 100%; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; font-size: 1rem; background-color: #fff; }
        input:focus, select:focus { outline: none; border-color: #4c0082; box-shadow: 0 0 0 1px rgb(255, 123, 0); }
        .error-msg { color: var(--error); font-size: 0.65rem; margin-top: 2px; display: none; }
        .form-group.error input, .form-group.error select { border-color: var(--error); }
        .form-group.error .error-msg { display: block; }
        button { width: 100%; padding: 8px; background-color: var(--primary); color: #3e005b; border: none; border-radius: 6px; font-size: 0.85rem; font-weight: 800; cursor: pointer; margin-top: 4px; }
        button:active { background-color: var(--primary-hover); color: #ffffff; }
        .alert { padding: 14px; border-radius: 8px; margin-bottom: 20px; text-align: center; font-weight: 500; }
        .alert-error { background-color: #fee2e2; color: var(--error); border: 1px solid #fecaca; }
        .switch-link { text-align: center; margin-top: 8px; font-size: 0.75rem; }
        .switch-link a { color: var(--primary); text-decoration: none; font-weight: 600; }
        .switch-link a:hover { text-decoration: underline; }
        @media (max-width: 768px) {
            .container {
                flex-direction: column;
                max-width: 350px;
            }

            .Logo{
                width: 100%;
                display: flex;
                justify-content: center;
            }

            img {
                width: 100%;
                max-width: 80%;
                height: 100%;
                object-fit: cover;
            }
        }
    </style>
</head>
<body>

    <div class="container">
        <div class="Logo">
            <img src="/Banner.jpeg">
        </div>
        <div class="Info">
            <h2>CONF56</h2>
            <p class="subtitle">Taxa de Inscrição: <b>R$ 60,00</b> (A partir de 10 anos)</p>
            <p>2° LOTE</p>
            {{ALERT}}
            <form action="/pagamento" method="POST" onsubmit="return validarFormulario(event)">
                <input type="hidden" name="categoria" value="Geral">
                <div class="form-group" id="group-tipo">
                    <label for="tipo">Tipo de Inscrição</label>
                    <select id="tipo" name="tipo" required onchange="atualizarValor()">
                        <option value="" disabled selected>Selecione...</option>
                        <option value="Participante">Participante</option>
                        <option value="Staff / Voluntario">Staff / Voluntário</option>
                    </select>
                    <div class="error-msg">Selecione o tipo de inscrição.</div>
                </div>
                <div class="form-group" id="group-nome">
                    <label for="nome">Nome Completo</label>
                    <input type="text" id="nome" name="nome" placeholder="Digite seu nome completo" required>
                    <div class="error-msg">Insira seu nome completo.</div>
                </div>
                <div class="form-group" id="group-idade">
                    <label for="idade">Idade</label>
                    <input type="number" id="idade" name="idade" placeholder="Ex: 25" min="10" max="120" inputmode="numeric" required>
                    <div class="error-msg">A idade mínima para esta aba é 10 anos.</div>
                </div>
                <div class="form-group" id="group-telefone">
                    <label for="telefone">Telefone / WhatsApp</label>
                    <input type="tel" id="telefone" name="telefone" placeholder="Somente números com DDD" inputmode="numeric" oninput="this.value = this.value.replace(/\\D/g, '')" required>
                    <div class="error-msg">Insira um número válido (mínimo 10 dígitos).</div>
                </div>
                <div class="form-group" id="group-igreja">
                    <label for="igreja">Qual Igreja é?</label>
                    <input type="text" id="igreja" name="igreja" placeholder="Nome da sua igreja" required>
                    <div class="error-msg">Informe o nome da sua igreja.</div>
                </div>
                <div class="form-group" id="group-pagamento">
                    <label for="modo_pagamento">Forma de pagamento</label>
                    <select id="modo_pagamento" name="modo_pagamento" required onchange="document.getElementById('group-data').style.display = this.value === 'Agendado' ? '' : 'none'; document.getElementById('data_pagamento').required = this.value === 'Agendado';">
                        <option value="" disabled selected>Selecione...</option>
                        <option value="Na hora">Pagar agora</option>
                        <option value="Agendado">Agendar pagamento (até 05/02/2027)</option>
                    </select>
                    <div class="error-msg">Escolha como deseja pagar.</div>
                </div>
                <div class="form-group" id="group-data" style="display: none;">
                    <label for="data_pagamento">Data do pagamento</label>
                    <input type="date" id="data_pagamento" name="data_pagamento" max="2027-02-05" onfocus="this.min = new Date().toLocaleDateString('sv-SE')">
                    <div class="error-msg">Escolha uma data entre hoje e 05/02/2027.</div>
                </div>
                <button type="submit" id="btn-pagar">Ir para o Pagamento</button>
            </form>
            <div class="switch-link">
                Procurando a inscrição infantil? <a href="/kids">Ir para o Evento Kids (5 a 9 anos)</a>
            </div>
        </div>
    </div>
    <script>
        function validarFormulario(event) {
            let isValid = true;
            let tipo = document.getElementById('tipo');
            let groupTipo = document.getElementById('group-tipo');
            if (!tipo.value) { groupTipo.classList.add('error'); isValid = false; } else { groupTipo.classList.remove('error'); }

            let nome = document.getElementById('nome');
            let groupNome = document.getElementById('group-nome');
            if (nome.value.trim().length < 3) { groupNome.classList.add('error'); isValid = false; } else { groupNome.classList.remove('error'); }

            let idade = document.getElementById('idade');
            let groupIdade = document.getElementById('group-idade');
            let val = parseInt(idade.value);
            if (isNaN(val) || val < 10 || val > 120) { groupIdade.classList.add('error'); isValid = false; } else { groupIdade.classList.remove('error'); }

            let telefone = document.getElementById('telefone');
            let groupTelefone = document.getElementById('group-telefone');
            let telClean = telefone.value.replace(/\\D/g, '');
            if (telClean.length < 10 || telClean.length > 11) { groupTelefone.classList.add('error'); isValid = false; } else { groupTelefone.classList.remove('error'); }

            let igreja = document.getElementById('igreja');
            let groupIgreja = document.getElementById('group-igreja');
            if (igreja.value.trim().length < 2) { groupIgreja.classList.add('error'); isValid = false; } else { groupIgreja.classList.remove('error'); }

            if (!isValid) event.preventDefault();
            return isValid;
        }
    </script>
</body>
</html>
"""

# HTML DO FORMULÁRIO KIDS (5 a 9 anos)
HTML_FORM_KIDS = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <link href="https://fonts.googleapis.com/css2?family=Montserrat:wght@700;800&display=swap" rel="stylesheet">
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>⛪</text></svg>">
    <title>Inscrição CONF Kids</title>
    <style>
        :root { --primary: #ff7926; --primary-hover: #4c0082; --bg-color: #6500a4; --card-bg: #ffffff; --text-main: #3e005b; --text-muted: #3e005b; --border: #110064; --error: #dc2626; }
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Montserrat', sans-serif, "Segoe UI", Roboto, sans-serif; }
        body {background-color: var(--bg-color);background: linear-gradient(-135deg, #00d5ff 0%, #ff3700 30%, #4f0099 100%); background-size: 100% 100%;background-repeat: no-repeat;color: var(--text-main);padding: 16px;display: flex;justify-content: center;align-items: center;min-height: 100vh;margin: 0;overflow-y: auto;}
        img{width: 100%; max-width: 250px; height: auto; border-radius: 8px; object-fit: cover;}
        .Info{flex: 1.2;display: flex; flex-direction: column; text-align: center;}
        .container { width: 100%; max-width: 600px; background: var(--card-bg); padding: 14px; border-radius: 10px; box-shadow: 0 4px 12px rgba(0, 0, 0, 0.05); display: flex;justify-content: space-between;gap: 14px}
        .Logo{flex: 1; display: flex;justify-content: center;align-items: center;}
        .Info{flex: 1; min-width: none;}
        h2 { text-align: center; margin-bottom: 4px; font-size: 1.5rem;font-family: 'Montserrat', sans-serif; font-weight: 800;}
        .subtitle { text-align: center; color: var(--text-muted); font-size: 0.7rem; margin-bottom: 10px; }
        .form-group { margin-bottom: 8px; }
        label { display: block; margin-bottom: 2px; font-weight: 600; font-size: 0.75rem;}
        option {background: #460072;color: #c7c7c7;}
        option:hover {background: #00d5ff;}
        input, select { color: #3e005b;width: 100%; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; font-size: 1rem; background-color: #fff; }
        input:focus, select:focus { outline: none; border-color: #4c0082; box-shadow: 0 0 0 1px rgb(255, 123, 0); }
        .error-msg { color: var(--error); font-size: 0.65rem; margin-top: 2px; display: none; }
        .form-group.error input, .form-group.error select { border-color: var(--error); }
        .form-group.error .error-msg { display: block; }
        button { width: 100%; padding: 8px; background-color: var(--primary); color: #3e005b; border: none; border-radius: 6px; font-size: 0.85rem; font-weight: 800; cursor: pointer; margin-top: 4px; }
        button:active { background-color: var(--primary-hover); color: #ffffff; }
        .alert { padding: 14px; border-radius: 8px; margin-bottom: 20px; text-align: center; font-weight: 500; }
        .alert-error { background-color: #fee2e2; color: var(--error); border: 1px solid #fecaca; }
        .switch-link { text-align: center; margin-top: 8px; font-size: 0.75rem; }
        .switch-link a { color: var(--primary); text-decoration: none; font-weight: 600; }
        .switch-link a:hover { text-decoration: underline; }
        @media (max-width: 768px) {
            .container {
                flex-direction: column;
                max-width: 350px;
            }

            .Logo{
                width: 100%;
                display: flex;
                justify-content: center;
            }

            img {
                width: 100%;
                max-width: 80%;
                height: 100%;
                object-fit: cover;
            }
        }
    </style>
</head>
<body>
    <div class="container">
        <div class="Logo">
            <img src="/Banner.jpeg">
        </div>
        <div class="Info">
            <h2>🎨 CONF Kids 🎈</h2>
            <p class="subtitle">Inscrição Infantil (De 5 a 9 anos) - <b>R$ 15,00</b></p>
            {{ALERT}}
            <form action="/pagamento" method="POST" onsubmit="return validarFormulario(event)">
                <input type="hidden" name="categoria" value="Kids">
                <input type="hidden" name="tipo" value="Participante Kids">
                <div class="form-group" id="group-nome">
                    <label for="nome">Nome da Criança</label>
                    <input type="text" id="nome" name="nome" placeholder="Nome completo da criança" required>
                    <div class="error-msg">Insira o nome da criança.</div>
                </div>
                <div class="form-group" id="group-idade">
                    <label for="idade">Idade da Criança</label>
                    <input type="number" id="idade" name="idade" placeholder="Ex: 7" min="5" max="9" inputmode="numeric" required>
                    <div class="error-msg">A idade para o Kids deve ser entre 5 e 9 anos.</div>
                </div>
                <div class="form-group" id="group-igreja">
                    <label for="igreja">Qual Igreja é?</label>
                    <input type="text" id="igreja" name="igreja" placeholder="Nome da igreja" required>
                    <div class="error-msg">Informe o nome da igreja.</div>
                </div>
                <div class="form-group" id="group-resp-nome">
                    <label for="resp_nome">Nome do Responsável</label>
                    <input type="text" id="resp_nome" name="resp_nome" placeholder="Nome do pai, mãe ou responsável" required>
                    <div class="error-msg">Informe o nome do responsável.</div>
                </div>
                <div class="form-group" id="group-resp-tel">
                    <label for="resp_tel">Telefone / WhatsApp do Responsável</label>
                    <input type="tel" id="resp_tel" name="resp_tel" placeholder="Somente números com DDD" inputmode="numeric" oninput="this.value = this.value.replace(/\\D/g, '')" required>
                    <div class="error-msg">Insira um telefone válido com DDD.</div>
                </div>
                <div class="form-group" id="group-pagamento">
                    <label for="modo_pagamento">Forma de pagamento</label>
                    <select id="modo_pagamento" name="modo_pagamento" required onchange="document.getElementById('group-data').style.display = this.value === 'Agendado' ? '' : 'none'; document.getElementById('data_pagamento').required = this.value === 'Agendado';">
                        <option value="" disabled selected>Selecione...</option>
                        <option value="Na hora">Pagar agora</option>
                        <option value="Agendado">Agendar pagamento (até 05/02/2027)</option>
                    </select>
                    <div class="error-msg">Escolha como deseja pagar.</div>
                </div>
                <div class="form-group" id="group-data" style="display: none;">
                    <label for="data_pagamento">Data do pagamento</label>
                    <input type="date" id="data_pagamento" name="data_pagamento" max="2027-02-05" onfocus="this.min = new Date().toLocaleDateString('sv-SE')">
                    <div class="error-msg">Escolha uma data entre hoje e 05/02/2027.</div>
                </div>
                <button type="submit">Ir para o Pagamento (R$ 15,00)</button>
            </form>
            <div class="switch-link">
                Inscrição CONF56 (acima de 10 anos)? <a href="/">Ir para o formulário Geral</a>
            </div>
        </div>
    </div>
    <script>
        function validarFormulario(event) {
            let isValid = true;

            let nome = document.getElementById('nome');
            let groupNome = document.getElementById('group-nome');
            if (nome.value.trim().length < 3) { groupNome.classList.add('error'); isValid = false; } else { groupNome.classList.remove('error'); }

            let idade = document.getElementById('idade');
            let groupIdade = document.getElementById('group-idade');
            let val = parseInt(idade.value);
            if (isNaN(val) || val < 5 || val > 9) { groupIdade.classList.add('error'); isValid = false; } else { groupIdade.classList.remove('error'); }

            let igreja = document.getElementById('igreja');
            let groupIgreja = document.getElementById('group-igreja');
            if (igreja.value.trim().length < 2) { groupIgreja.classList.add('error'); isValid = false; } else { groupIgreja.classList.remove('error'); }

            let respNome = document.getElementById('resp_nome');
            let groupRespNome = document.getElementById('group-resp-nome');
            if (respNome.value.trim().length < 3) { groupRespNome.classList.add('error'); isValid = false; } else { groupRespNome.classList.remove('error'); }

            let respTel = document.getElementById('resp_tel');
            let groupRespTel = document.getElementById('group-resp-tel');
            let telClean = respTel.value.replace(/\\D/g, '');
            if (telClean.length < 10 || telClean.length > 11) { groupRespTel.classList.add('error'); isValid = false; } else { groupRespTel.classList.remove('error'); }

            if (!isValid) event.preventDefault();
            return isValid;
        }
    </script>
</body>
</html>
"""

HTML_PAGAMENTO = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <link href="https://fonts.googleapis.com/css2?family=Montserrat:wght@700;800&display=swap" rel="stylesheet">
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>⛪</text></svg>">
    <title>Pagamento PIX - R$ {{VALOR_STR}}</title>
    <style>
        :root { --primary: #ff7926; --success: #00d315; --bg-color: #6500a4; --card-bg: #ffffff; --text-main: #3e005b; --text-muted: #3e005b; --border: #110064; }
        * { text-align: center;box-sizing: border-box; margin: 0; padding: 0; font-family: 'Montserrat', sans-serif; }
        body {background-color: var(--bg-color);background: linear-gradient(-135deg, #00d5ff 0%, #ff3700 30%, #4f0099 100%); background-size: 100% 100%;background-repeat: no-repeat;color: var(--text-main);padding: 16px;display: flex;justify-content: center;align-items: center;min-height: 100vh;margin: 0;overflow-y: auto;}
        .container {width: 100%; max-width: 600px; background: var(--card-bg); padding: 14px; border-radius: 10px; box-shadow: 0 4px 12px rgba(0, 0, 0, 0.05); display: flex;flex-direction: column;justify-content: space-between;gap: 14px}
        h2 { margin-bottom: 4px; font-size: 1.5rem;font-family: 'Montserrat', sans-serif; font-weight: 800;}
        .valor-destaque { font-size: 1.2rem; color: var(--primary); font-weight: bold; margin-bottom: 14px; }
        .pix-box { background: #f1f5f9; padding: 14px; border-radius: 10px; margin-bottom: 12px; word-break: break-all; font-family: monospace; font-size: 0.85rem; border: 1px dashed var(--border); text-align: left; max-height: 90px; overflow-y: auto; }
        .instruction { font-size: 0.88rem; color: var(--text-main); margin-bottom: 16px; line-height: 1.4; text-align: left; background: #fffbeb; border: 1px solid #fef3c7; padding: 12px; border-radius: 8px; }
        button { width: 100%; padding: 14px; background-color: var(--success); color: #3e005b; border: none; border-radius: 8px; font-size: 1.05rem; font-weight: 800; cursor: pointer; transition: background 0.2s; }
        button:active { background-color: #06f25c; }
        .btn-voltar { background-color: var(--text-muted); color: #ffffff; margin-top: 10px; }
        @media (max-width: 768px) {
            .container {
                flex-direction: column;
                max-width: 350px;
            }

            .Logo{
                width: 100%;
                display: flex;
                justify-content: center;
            }

            img {
                width: 100%;
                max-width: 80%;
                height: 100%;
                object-fit: cover;
            }
        }
    </style>
</head>
<body>
    <div class="container">
        <h2>Quase lá, {{NOME}}!</h2>
        <div class="valor-destaque">Valor: R$ {{VALOR_STR}}</div>

        <div class="instruction">
            <strong>Instruções de Pagamento:</strong><br>
            {{INSTRUCOES}}
        </div>

        <p style="font-size: 0.85rem; font-weight: 600; margin-bottom: 4px; text-align: left;">PIX Copia e Cola:</p>
        <div class="pix-box" id="pixKey">{{PIX_PAYLOAD}}</div>

        <button onclick="copiarChave()" style="background-color: var(--primary); margin-bottom: 16px;">Copiar Código PIX</button>

        <form action="/finalizar" method="POST">
            <input type="hidden" name="categoria" value="{{CATEGORIA}}">
            <input type="hidden" name="tipo" value="{{TIPO}}">
            <input type="hidden" name="nome" value="{{NOME}}">
            <input type="hidden" name="idade" value="{{IDADE}}">
            <input type="hidden" name="telefone" value="{{TELEFONE}}">
            <input type="hidden" name="igreja" value="{{IGREJA}}">
            <input type="hidden" name="resp_nome" value="{{RESP_NOME}}">
            <input type="hidden" name="resp_tel" value="{{RESP_TEL}}">
            <input type="hidden" name="modo_pagamento" value="{{MODO}}">
            <input type="hidden" name="data_pagamento" value="{{DATA_PAG}}">

            <button type="submit">{{BOTAO}}</button>
        </form>

        <form action="{{VOLTAR_URL}}" method="GET">
            <button type="submit" class="btn-voltar">Voltar / Corrigir Dados</button>
        </form>
    </div>

    <script>
        function copiarChave() {
            let chave = document.getElementById('pixKey').innerText;
            navigator.clipboard.writeText(chave).then(() => {
                alert('Código PIX copiado!');
            });
        }
    </script>
</body>
</html>
"""

HTML_SUCESSO = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <link href="https://fonts.googleapis.com/css2?family=Montserrat:wght@700;800&display=swap" rel="stylesheet">
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>⛪</text></svg>">
    <title>Inscrição Registrada</title>
    <style>
        :root { --success: #ffae00; --bg-color: #6500a4; --card-bg: #ffffff; --text-main: #3e005b; --text-muted: #3e005b; }
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Montserrat', sans-serif; }
        body { background-color: var(--bg-color);background: linear-gradient(-135deg, #00d5ff 0%, #ff3700 30%, #4f0099 100%); background-size: 100% 100%;background-repeat: no-repeat;color: var(--text-main);padding: 16px;display: flex;justify-content: center;align-items: center;min-height: 100vh;margin: 0;overflow-y: auto;}
        .container { width: 100%; max-width: 480px; background: var(--card-bg); padding: 32px 24px; border-radius: 16px; box-shadow: 0 4px 12px rgba(0, 0, 0, 0.05); text-align: center; }
        h2 { color: var(--success); margin-bottom: 12px; font-size: 1.6rem; }
        p { color: var(--text-muted); font-size: 1rem; line-height: 1.5; margin-bottom: 24px; }
        button { width: 100%; padding: 14px; background-color: var(--success); color: #3e005b; border: none; border-radius: 8px; font-size: 1.05rem; font-weight: 800; cursor: pointer; }
    </style>
</head>
<body>
    <div class="container">
        <h2>Inscrição Registrada!</h2>
        <p>Sua inscrição foi salva com sucesso. Crie expectativa! Deus te abençoe!</p>
        <form action="/" method="GET">
            <button type="submit">Fazer Outra Inscrição</button>
        </form>
    </div>
</body>
</html>
"""


def resolver_pagamento(modo: str, data_str: str):
    """Valida a forma de pagamento escolhida. Retorna (data_final, erro)."""
    hoje = datetime.now(FUSO_LOCAL).date()
    if modo == "Na hora":
        return hoje.isoformat(), None
    if modo == "Agendado":
        try:
            data = date.fromisoformat(data_str)
        except ValueError:
            return None, "Escolha uma data válida para o pagamento."
        if data < hoje:
            return None, "A data do pagamento não pode estar no passado."
        if data > DATA_LIMITE_AGENDAMENTO:
            return None, "O pagamento pode ser agendado até 05/02/2027."
        return data.isoformat(), None
    return None, "Escolha como deseja pagar: pagar agora ou agendar o pagamento."


def formatar_data_br(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%d/%m/%Y")
    except (ValueError, TypeError):
        return iso


def calcular_valor(categoria: str, tipo: str) -> float:
    if categoria == "Kids":
        return VALOR_KIDS
    if tipo.lower().startswith("staff"):
        return VALOR_STAFF
    return VALOR_GERAL


def link_lembrete_wa(categoria: str, tipo: str, nome: str, resp_nome: str, telefone: str) -> str:
    """Monta o link wa.me com o lembrete de pagamento já escrito, incluindo o código PIX."""
    valor = calcular_valor(categoria, tipo)
    valor_str = f"{valor:.2f}".replace('.', ',')
    if categoria == 'Kids':
        destinatario = resp_nome or nome
        texto = f"Olá, {destinatario}! Hoje é o dia combinado para o pagamento da inscrição de {nome} na CONF56. Valor: R$ {valor_str}."
    else:
        texto = f"Olá, {nome}! Hoje é o dia combinado para o pagamento da sua inscrição na CONF56. Valor: R$ {valor_str}."
    if PIX_CHAVE:
        pix = gerar_payload_pix(
            chave=PIX_CHAVE,
            nome=PIX_RECEBEDOR,
            cidade=PIX_CIDADE,
            valor=valor,
            txid=f"EVT{telefone[-4:] if len(telefone) >= 4 else '0000'}",
        )
        texto += f"\n\nPara pagar, copie o código PIX abaixo e cole no app do seu banco:\n{pix}"
    texto += "\n\nSe já pagou, desconsidere esta mensagem."
    digitos = "".join(filter(str.isdigit, telefone or ""))
    if len(digitos) in (10, 11):
        digitos = "55" + digitos
    return f"https://wa.me/{digitos}?text={urllib.parse.quote(texto)}"


def esc(valor) -> str:
    """Escapa texto digitado pelo usuário antes de colocar em HTML."""
    return html.escape(str(valor if valor is not None else ""), quote=True)


class SimpleServer(BaseHTTPRequestHandler):

    # ---------- AUTENTICAÇÃO DO PAINEL ----------
    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()

    def autorizado(self):
        if not ADMIN_PASS:
            return False
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            decodificado = base64.b64decode(header[6:]).decode("utf-8")
        except Exception:
            return False
        usuario, _, senha = decodificado.partition(":")
        return hmac.compare_digest(usuario, ADMIN_USER) and hmac.compare_digest(senha, ADMIN_PASS)

    def pedir_login(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Painel da Lideranca"')
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write("Acesso restrito.".encode("utf-8"))

    # ---------- GET ----------
    def do_GET(self):
        parsed_path = urllib.parse.urlparse(self.path)
        path = parsed_path.path

        if path.startswith('/admin') and not self.autorizado():
            self.pedir_login()
            return

        if path == '/kids':
            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.end_headers()
            page = HTML_FORM_KIDS.replace("{{ALERT}}", "")
            self.wfile.write(page.encode("utf-8"))
            return

        elif path == '/Banner.jpeg':
            caminho = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Banner.jpeg")
            try:
                with open(caminho, "rb") as f:
                    dados = f.read()
                self.send_response(200)
                self.send_header("Content-type", "image/jpeg")
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(dados)
            except FileNotFoundError:
                self.send_response(404)
                self.end_headers()
            return

        elif path == '/health':
            self.send_response(200)
            self.send_header("Content-type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")
            return

        elif path == '/admin':
            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

            try:
                conn = conectar()
                cursor = conn.cursor()
                cursor.execute("""
                    SELECT id, categoria, tipo, nome, idade, telefone, igreja, responsavel_nome, responsavel_tel, status, data_registro, modo_pagamento, data_pagamento
                    FROM inscricoes ORDER BY id DESC
                """)
                rows = cursor.fetchall()
                conn.close()
            except Exception as e:
                rows = []

            html_tabela = """<!DOCTYPE html>
            <html lang="pt-BR">
            <head>
                <meta charset="UTF-8"><title>Painel da Liderança - Inscrições</title>
                <style>
                    body { font-family: sans-serif; background: #f8fafc; padding: 20px; color: #1e293b; max-width: 1300px; margin: 0 auto; }
                    .header-flex { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; flex-wrap: wrap; gap: 10px; }
                    h2 { margin: 0; }
                    .actions-bar { display: flex; gap: 10px; margin-bottom: 16px; flex-wrap: wrap; }
                    input[type="text"] { padding: 10px 14px; border: 1px solid #cbd5e1; border-radius: 8px; font-size: 0.95rem; width: 300px; }
                    .btn { padding: 10px 16px; background: #2563eb; color: #fff; border: none; border-radius: 8px; font-weight: 600; cursor: pointer; text-decoration: none; font-size: 0.9rem; display: inline-block; }
                    .btn-success { background: #16a34a; }
                    .btn:hover { opacity: 0.9; }
                    table { width: 100%; border-collapse: collapse; background: #fff; border-radius: 8px; overflow: hidden; box-shadow: 0 2px 8px rgba(0,0,0,0.05); }
                    th, td { padding: 12px 14px; text-align: left; border-bottom: 1px solid #e2e8f0; font-size: 0.85rem; }
                    th { background: #2563eb; color: #fff; }
                    tr:hover { background: #f1f5f9; }
                    select.status-select { padding: 6px 10px; border-radius: 6px; border: 1px solid #cbd5e1; font-weight: 600; font-size: 0.85rem; cursor: pointer; }
                    .status-pendente { background: #fef3c7; color: #d97706; }
                    .status-concluido { background: #dcfce7; color: #15803d; }
                    .status-invalido { background: #fee2e2; color: #dc2626; }
                    .tag-geral { background: #dbeafe; color: #1e40af; padding: 4px 8px; border-radius: 4px; font-weight: bold; }
                    .tag-kids { background: #fef3c7; color: #b45309; padding: 4px 8px; border-radius: 4px; font-weight: bold; }
                    .btn-excluir { background: #dc2626; color: #fff; border: none; padding: 6px 10px; border-radius: 6px; cursor: pointer; font-size: 0.85rem; font-weight: bold; }
                    .btn-excluir:hover { background: #b91c1c; }
                    .lembretes { background: #fff; border-radius: 8px; padding: 16px; margin-bottom: 20px; box-shadow: 0 2px 8px rgba(0,0,0,0.05); border-left: 4px solid #25d366; }
                    .lembretes h3 { margin-bottom: 6px; font-size: 1.05rem; }
                    .lembretes .hint { color: #64748b; font-size: 0.85rem; margin-bottom: 10px; }
                    .lembretes table { box-shadow: none; }
                    .btn-wa { background: #25d366; color: #fff; }
                </style>
            </head>
            <body>
                <div class="header-flex">
                    <h2>Painel de Controle - Inscrições Geral & Kids</h2>
                    <a href="/admin/exportar" class="btn btn-success">📥 Exportar para CSV / Excel</a>
                </div>

                {{LEMBRETES}}
                <div class="actions-bar">
                    <input type="text" id="searchInput" placeholder="Pesquisar por nome, igreja, responsável..." onkeyup="filtrarTabela()">
                </div>

                <table id="tabelaInscricoes">
                    <thead>
                        <tr>
                            <th>ID</th><th>Categoria</th><th>Tipo</th><th>Nome</th><th>Idade</th><th>Contato / Resp.</th><th>Igreja</th><th>Status</th><th>Data</th><th>Pagamento</th><th>Data do pagamento</th><th>Ações</th>
                        </tr>
                    </thead>
                    <tbody>"""

            # Pagamentos agendados para hoje: lista com link de lembrete pelo wa.me
            hoje_iso = datetime.now(FUSO_LOCAL).date().isoformat()
            hoje_br = formatar_data_br(hoje_iso)
            agendados_hoje = [
                r for r in rows
                if r[11] == 'Agendado' and r[12] == hoje_iso and r[9] == 'Pendente'
            ]
            if agendados_hoje:
                linhas_lembrete = ""
                for r in agendados_hoje:
                    categoria_r, tipo_r, nome_r = r[1], r[2], r[3]
                    contato_r = r[8] if categoria_r == 'Kids' else r[5]
                    resp_r = r[7]
                    valor_str_r = f"{calcular_valor(categoria_r, tipo_r):.2f}".replace('.', ',')
                    link_r = link_lembrete_wa(categoria_r, tipo_r, nome_r, resp_r, contato_r)
                    linhas_lembrete += f"""
                        <tr>
                            <td><b>{esc(nome_r)}</b></td>
                            <td>{'Kids' if categoria_r == 'Kids' else 'Geral'}</td>
                            <td>R$ {esc(valor_str_r)}</td>
                            <td>{esc(contato_r)}</td>
                            <td><a class="btn btn-wa" href="{esc(link_r)}" target="_blank" rel="noopener">Enviar lembrete</a></td>
                        </tr>"""
                lembretes_html = f"""
                <section class="lembretes">
                    <h3>Pagamentos agendados para hoje ({esc(hoje_br)}): {len(agendados_hoje)}</h3>
                    <p class="hint">Clique em "Enviar lembrete": o WhatsApp abre com a mensagem pronta, incluindo o código PIX. Confira e aperte enviar.</p>
                    <table>
                        <thead><tr><th>Nome</th><th>Categoria</th><th>Valor</th><th>Contato</th><th>Ação</th></tr></thead>
                        <tbody>{linhas_lembrete}</tbody>
                    </table>
                </section>"""
            else:
                lembretes_html = f"""
                <section class="lembretes">
                    <h3>Pagamentos agendados para hoje ({esc(hoje_br)}): nenhum</h3>
                </section>"""
            html_tabela = html_tabela.replace("{{LEMBRETES}}", lembretes_html)

            if not rows:
                html_tabela += "<tr id='vazioRow'><td colspan='12' style='text-align: center; color: #64748b;'>Nenhuma inscrição cadastrada ainda.</td></tr>"
            else:
                for row in rows:
                    r_id, categoria, tipo, nome, idade, telefone, igreja, resp_nome, resp_tel, status, data_reg, modo, data_pag = row

                    status_class = "status-pendente"
                    if status == "Concluído": status_class = "status-concluido"
                    elif status == "Inválido": status_class = "status-invalido"

                    cat_badge = '<span class="tag-geral">Geral</span>' if categoria == 'Geral' else '<span class="tag-kids">Kids</span>'

                    # Escapa tudo que veio de digitação das pessoas
                    tipo_h = esc(tipo)
                    nome_h = esc(nome)
                    idade_h = esc(idade)
                    igreja_h = esc(igreja)
                    data_h = esc(data_reg)
                    modo_txt = esc(modo or "Registro antigo")
                    data_pag_val = esc(data_pag or "")

                    if categoria == 'Kids':
                        contato_info = f"<b>Resp:</b> {esc(resp_nome)}<br><b>Tel:</b> {esc(resp_tel)}"
                    else:
                        contato_info = f"<b>Tel:</b> {esc(telefone)}"

                    html_tabela += f"""
                    <tr>
                        <td>{int(r_id)}</td>
                        <td>{cat_badge}</td>
                        <td>{tipo_h}</td>
                        <td><b>{nome_h}</b></td>
                        <td>{idade_h} anos</td>
                        <td>{contato_info}</td>
                        <td>{igreja_h}</td>
                        <td>
                            <select class="status-select {status_class}" onchange="atualizarStatus({int(r_id)}, this)">
                                <option value="Pendente" {'selected' if status == 'Pendente' else ''}>Pendente</option>
                                <option value="Concluído" {'selected' if status == 'Concluído' else ''}>Concluído</option>
                                <option value="Inválido" {'selected' if status == 'Inválido' else ''}>Inválido</option>
                            </select>
                        </td>
                        <td>{data_h}</td>
                        <td>{modo_txt}</td>
                        <td><input type="date" value="{data_pag_val}" onchange="atualizarData({int(r_id)}, this)"></td>
                        <td>
                            <button class="btn-excluir" onclick="excluirInscricao({int(r_id)})">Excluir</button>
                        </td>
                    </tr>"""

            html_tabela += """
                    </tbody>
                </table>

                <script>
                    function filtrarTabela() {
                        let input = document.getElementById("searchInput").value.toLowerCase();
                        let table = document.getElementById("tabelaInscricoes");
                        let tr = table.getElementsByTagName("tr");

                        for (let i = 1; i < tr.length; i++) {
                            let row = tr[i];
                            if (row.id === "vazioRow") continue;
                            let text = row.innerText.toLowerCase();
                            if (text.includes(input)) {
                                row.style.display = "";
                            } else {
                                row.style.display = "none";
                            }
                        }
                    }

                    function atualizarStatus(id, selectElement) {
                        let novoStatus = selectElement.value;
                        selectElement.className = "status-select";
                        if (novoStatus === "Concluído") selectElement.classList.add("status-concluido");
                        else if (novoStatus === "Inválido") selectElement.classList.add("status-invalido");
                        else selectElement.classList.add("status-pendente");

                        fetch('/admin/status', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                            body: 'id=' + id + '&status=' + encodeURIComponent(novoStatus)
                        }).then(res => {
                            if (!res.ok) alert('Erro ao atualizar status');
                        });
                    }

                    function atualizarData(id, input) {
                        if (!input.value) { alert('Escolha uma data.'); return; }
                        fetch('/admin/data', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                            body: 'id=' + id + '&data_pagamento=' + encodeURIComponent(input.value)
                        }).then(res => {
                            if (!res.ok) alert('Erro ao atualizar a data');
                        });
                    }

                    function excluirInscricao(id) {
                        if (confirm('Tem certeza que deseja excluir esta inscrição?')) {
                            fetch('/admin/excluir', {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                                body: 'id=' + id
                            }).then(res => {
                                if (res.ok) {
                                    location.reload();
                                } else {
                                    alert('Erro ao excluir');
                                }
                            });
                        }
                    }
                </script>
            </body>
            </html>"""

            self.wfile.write(html_tabela.encode("utf-8"))
            return

        elif path == '/admin/exportar':
            self.send_response(200)
            self.send_header("Content-type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", "attachment; filename=inscricoes_evento_completo.csv")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

            conn = conectar()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, categoria, tipo, nome, idade, telefone, igreja, responsavel_nome, responsavel_tel, status, data_registro, modo_pagamento, data_pagamento
                FROM inscricoes ORDER BY id DESC
            """)
            rows = cursor.fetchall()
            conn.close()

            output = io.StringIO()
            writer = csv.writer(output, delimiter=';')
            writer.writerow(["ID", "Categoria", "Tipo", "Nome", "Idade", "Telefone", "Igreja", "Responsável Nome", "Responsável Tel", "Status", "Data de Registro", "Forma de Pagamento", "Data do Pagamento"])
            for row in rows:
                writer.writerow(row)

            self.wfile.write(output.getvalue().encode("utf-8-sig"))
            return

        # Rota padrão '/' (Geral)
        self.send_response(200)
        self.send_header("Content-type", "text/html; charset=utf-8")
        self.end_headers()
        page = HTML_FORM.replace("{{ALERT}}", "")
        self.wfile.write(page.encode("utf-8"))

    # ---------- POST ----------
    def do_POST(self):
        if self.path.startswith('/admin') and not self.autorizado():
            self.pedir_login()
            return

        content_length = int(self.headers.get('Content-Length', 0))
        post_data = self.rfile.read(content_length).decode('utf-8')
        params = urllib.parse.parse_qs(post_data)

        if self.path == '/pagamento':
            categoria = params.get('categoria', ['Geral'])[0].strip()
            tipo = params.get('tipo', ['Participante'])[0].strip()
            nome = params.get('nome', [''])[0].strip()
            idade = params.get('idade', [''])[0].strip()
            igreja = params.get('igreja', [''])[0].strip()

            modo_pag = params.get('modo_pagamento', [''])[0].strip()
            data_pag_in = params.get('data_pagamento', [''])[0].strip()
            data_final, erro_pag = resolver_pagamento(modo_pag, data_pag_in)
            if erro_pag:
                self.send_response(200)
                self.send_header("Content-type", "text/html; charset=utf-8")
                self.end_headers()
                alert = f'<div class="alert alert-error">{esc(erro_pag)}</div>'
                target_form = HTML_FORM_KIDS if categoria == 'Kids' else HTML_FORM
                page = target_form.replace("{{ALERT}}", alert)
                self.wfile.write(page.encode("utf-8"))
                return

            if categoria == 'Kids':
                valor = VALOR_KIDS
                valor_str = f"{VALOR_KIDS:.2f}".replace('.', ',')
                telefone = params.get('resp_tel', [''])[0].strip()
                resp_nome = params.get('resp_nome', [''])[0].strip()
                resp_tel = params.get('resp_tel', [''])[0].strip()
                voltar_url = "/kids"
            else:
                if tipo.lower().startswith("staff"):
                    valor = VALOR_STAFF
                else:
                    valor = VALOR_GERAL
                valor_str = f"{valor:.2f}".replace('.', ',')
                telefone = params.get('telefone', [''])[0].strip()
                resp_nome = ""
                resp_tel = ""
                voltar_url = "/"

            if not nome or not idade or not igreja:
                self.send_response(200)
                self.send_header("Content-type", "text/html; charset=utf-8")
                self.end_headers()
                alert = '<div class="alert alert-error">Preencha todos os campos corretamente.</div>'
                target_form = HTML_FORM_KIDS if categoria == 'Kids' else HTML_FORM
                page = target_form.replace("{{ALERT}}", alert)
                self.wfile.write(page.encode("utf-8"))
                return

            # Se a chave PIX não foi configurada no servidor, não gera um código inválido
            if not PIX_CHAVE:
                print("ERRO: variável de ambiente PIX_CHAVE não definida.")
                self.send_response(503)
                self.send_header("Content-type", "text/html; charset=utf-8")
                self.end_headers()
                alert = '<div class="alert alert-error">Pagamento temporariamente indisponível. Avise a liderança do evento.</div>'
                target_form = HTML_FORM_KIDS if categoria == 'Kids' else HTML_FORM
                page = target_form.replace("{{ALERT}}", alert)
                self.wfile.write(page.encode("utf-8"))
                return

            if modo_pag == "Agendado":
                instrucoes = (
                    f"1. Sua inscrição ficará registrada, com pagamento agendado para <b>{formatar_data_br(data_final)}</b>.<br>"
                    f"2. Pague até essa data usando o código abaixo, no valor exato de <b>R$ {valor_str}</b>.<br>"
                    "3. Clique no botão abaixo para concluir sua inscrição."
                )
                botao = "Concluir Inscrição (pagamento agendado)"
            else:
                instrucoes = (
                    "1. Copie o código PIX abaixo.<br>"
                    f"2. Pague o valor exato de <b>R$ {valor_str}</b> no app do seu banco.<br>"
                    "3. Após o pagamento, clique no botão abaixo para concluir sua inscrição."
                )
                botao = "Já Paguei / Concluir Inscrição"

            pix_payload = gerar_payload_pix(
                chave=PIX_CHAVE,
                nome=PIX_RECEBEDOR,
                cidade=PIX_CIDADE,
                valor=valor,
                txid=f"EVT{telefone[-4:] if len(telefone)>=4 else '0000'}"
            )

            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.end_headers()

            page = HTML_PAGAMENTO.replace("{{NOME}}", esc(nome))\
                                 .replace("{{CATEGORIA}}", esc(categoria))\
                                 .replace("{{TIPO}}", esc(tipo))\
                                 .replace("{{IDADE}}", esc(idade))\
                                 .replace("{{TELEFONE}}", esc(telefone))\
                                 .replace("{{IGREJA}}", esc(igreja))\
                                 .replace("{{RESP_NOME}}", esc(resp_nome))\
                                 .replace("{{RESP_TEL}}", esc(resp_tel))\
                                 .replace("{{VALOR_STR}}", valor_str)\
                                 .replace("{{PIX_PAYLOAD}}", pix_payload)\
                                 .replace("{{VOLTAR_URL}}", voltar_url)\
                                 .replace("{{INSTRUCOES}}", instrucoes)\
                                 .replace("{{BOTAO}}", botao)\
                                 .replace("{{MODO}}", esc(modo_pag))\
                                 .replace("{{DATA_PAG}}", esc(data_final))
            self.wfile.write(page.encode("utf-8"))

        elif self.path == '/finalizar':
            categoria = params.get('categoria', ['Geral'])[0].strip()
            tipo = params.get('tipo', ['Participante'])[0].strip()
            nome = params.get('nome', [''])[0].strip()
            idade_str = params.get('idade', [''])[0].strip()
            telefone = params.get('telefone', [''])[0].strip()
            igreja = params.get('igreja', [''])[0].strip()
            resp_nome = params.get('resp_nome', [''])[0].strip()
            resp_tel = params.get('resp_tel', [''])[0].strip()

            modo_pag = params.get('modo_pagamento', [''])[0].strip()
            data_pag_in = params.get('data_pagamento', [''])[0].strip()
            data_final, erro_pag = resolver_pagamento(modo_pag, data_pag_in)
            if erro_pag:
                self.send_response(400)
                self.send_header("Content-type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(f"<h2 style='font-family:sans-serif;text-align:center;margin-top:40px'>{esc(erro_pag)}</h2>".encode("utf-8"))
                return

            salvou = False
            try:
                conn = conectar()
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO inscricoes (categoria, tipo, nome, idade, telefone, igreja, responsavel_nome, responsavel_tel, status, modo_pagamento, data_pagamento)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (categoria, tipo, nome, int(idade_str), telefone, igreja, resp_nome, resp_tel, 'Pendente', modo_pag, data_final)
                )
                conn.commit()
                conn.close()
                salvou = True
            except Exception as e:
                print("Erro ao salvar:", e)

            if not salvou:
                self.send_response(500)
                self.send_header("Content-type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<h2 style='font-family:sans-serif;text-align:center;margin-top:40px'>Não foi possível salvar sua inscrição. Volte e tente novamente em alguns instantes.</h2>".encode("utf-8"))
                return

            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(HTML_SUCESSO.encode("utf-8"))

        elif self.path == '/admin/status':
            r_id = params.get('id', [''])[0].strip()
            novo_status = params.get('status', [''])[0].strip()

            if novo_status not in STATUS_VALIDOS:
                self.send_response(400)
                self.end_headers()
                return

            try:
                conn = conectar()
                cursor = conn.cursor()
                cursor.execute("UPDATE inscricoes SET status = ? WHERE id = ?", (novo_status, r_id))
                conn.commit()
                conn.close()
                self.send_response(200)
            except Exception:
                self.send_response(500)
            self.end_headers()

        elif self.path == '/admin/excluir':
            r_id = params.get('id', [''])[0].strip()

            try:
                conn = conectar()
                cursor = conn.cursor()
                cursor.execute("DELETE FROM inscricoes WHERE id = ?", (r_id,))
                conn.commit()
                conn.close()
                self.send_response(200)
            except Exception:
                self.send_response(500)
            self.end_headers()

        elif self.path == '/admin/data':
            r_id = params.get('id', [''])[0].strip()
            nova_data = params.get('data_pagamento', [''])[0].strip()

            try:
                data_ok = date.fromisoformat(nova_data).isoformat()
            except ValueError:
                self.send_response(400)
                self.end_headers()
                return

            try:
                conn = conectar()
                cursor = conn.cursor()
                cursor.execute("UPDATE inscricoes SET data_pagamento = ? WHERE id = ?", (data_ok, r_id))
                conn.commit()
                conn.close()
                self.send_response(200)
            except Exception:
                self.send_response(500)
            self.end_headers()



if __name__ == '__main__':
    init_db()

    if not ADMIN_PASS:
        print("AVISO: ADMIN_PASS não definida. O painel /admin ficará bloqueado até você definir essa variável de ambiente.")
    if not PIX_CHAVE:
        print("AVISO: PIX_CHAVE não definida. O pagamento não funcionará até você definir essa variável de ambiente.")

    port = int(os.environ.get("PORT", 8080))
    server_address = ('', port)
    httpd = ThreadingHTTPServer(server_address, SimpleServer)
    print(f"Servidor rodando na porta {port}...")
    httpd.serve_forever()
