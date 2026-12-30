from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.parse
import urllib.request
import sqlite3
import csv
import io
import os
import json
import uuid
import base64
import hmac
import html
import threading
from datetime import datetime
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


# CONFIGURAÇÕES (defina como variáveis de ambiente no Render)
# ADMIN_USER / ADMIN_PASS: login do painel /admin e senha da opção ADM na página de pagamento
# MP_ACCESS_TOKEN: Access Token de produção do Mercado Pago
# MP_PAYER_EMAIL: e-mail usado na cobrança PIX (o Mercado Pago exige um e-mail do pagador)
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASS = os.environ.get("ADMIN_PASS", "")
MP_ACCESS_TOKEN = os.environ.get("MP_ACCESS_TOKEN", "").strip()
MP_PAYER_EMAIL = os.environ.get("MP_PAYER_EMAIL", "").strip()
MP_URL = "https://api.mercadopago.com"

STATUS_VALIDOS = ("Pendente", "Concluído", "Inválido")
FORMA_PIX = "PIX (Mercado Pago)"
FORMA_ADM = "Cartão ou dinheiro (ADM)"
LIMITE_COMPROVANTE = 100 * 1024 * 1024  # 100 MB
INSTAGRAM = "https://www.instagram.com/ieqjardimgraziela/"

# VALORES DAS INSCRIÇÕES
VALOR_GERAL = 60.00
VALOR_STAFF = 45.00
VALOR_KIDS = 15.00

FUSO_LOCAL = ZoneInfo("America/Sao_Paulo")

# Trava para impedir que a mesma cobrança PIX seja salva duas vezes
_trava = threading.Lock()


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
    """Adiciona as colunas novas em bancos antigos e preenche a data das inscrições antigas
    com o dia em que foram feitas."""
    conn = conectar()
    cursor = conn.cursor()
    tipo_blob = "BYTEA" if USA_POSTGRES else "BLOB"
    novas_colunas = [
        ("modo_pagamento", "TEXT"),
        ("data_pagamento", "TEXT"),
        ("mp_payment_id", "TEXT"),
        ("comprovante", tipo_blob),
        ("comprovante_tipo", "TEXT"),
        ("comprovante_nome", "TEXT"),
    ]
    for coluna, tipo in novas_colunas:
        if not coluna_existe(cursor, "inscricoes", coluna):
            cursor.execute(f"ALTER TABLE inscricoes ADD COLUMN {coluna} {tipo}")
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

# PÁGINA DE PAGAMENTO (QR code PIX gerado pelo Mercado Pago + verificação automática)
PAGINA_PAGAMENTO = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <link href="https://fonts.googleapis.com/css2?family=Montserrat:wght@700;800&display=swap" rel="stylesheet">
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>⛪</text></svg>">
    <title>Pagamento PIX - R$ __VALOR__</title>
    <style>
        :root { --primary: #ff7926; --success: #00d315; --bg-color: #6500a4; --card-bg: #ffffff; --text-main: #3e005b; --text-muted: #3e005b; --border: #110064; }
        * { text-align: center; box-sizing: border-box; margin: 0; padding: 0; font-family: 'Montserrat', sans-serif; }
        body {background-color: var(--bg-color);background: linear-gradient(-135deg, #00d5ff 0%, #ff3700 30%, #4f0099 100%); background-size: 100% 100%;background-repeat: no-repeat;color: var(--text-main);padding: 16px;display: flex;justify-content: center;align-items: center;min-height: 100vh;margin: 0;overflow-y: auto;}
        .container {width: 100%; max-width: 600px; background: var(--card-bg); padding: 14px; border-radius: 10px; box-shadow: 0 4px 12px rgba(0, 0, 0, 0.05); display: flex;flex-direction: column;justify-content: space-between;gap: 14px}
        h2 { margin-bottom: 4px; font-size: 1.5rem; font-weight: 800;}
        .valor-destaque { font-size: 1.2rem; color: var(--primary); font-weight: bold; margin-bottom: 14px; }
        .qr-box { display: flex; justify-content: center; margin-bottom: 12px; }
        .qr-box img { width: 100%; max-width: 260px; height: auto; border-radius: 8px; border: 1px solid var(--border); cursor: pointer; }
        .instruction { font-size: 0.88rem; color: var(--text-main); margin-bottom: 16px; line-height: 1.4; text-align: left; background: #fffbeb; border: 1px solid #fef3c7; padding: 12px; border-radius: 8px; }
        .status { font-size: 0.9rem; font-weight: 600; }
        button { width: 100%; padding: 14px; border: none; border-radius: 8px; font-size: 1rem; font-weight: 800; cursor: pointer; color: #3e005b; }
        .btn-adm { background: #e5e7eb; margin-top: 10px; }
        .btn-voltar { background: var(--text-muted); color: #ffffff; margin-top: 10px; }
        .adm-box { display: none; margin-top: 10px; }
        .adm-box input { width: 100%; padding: 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 1rem; margin-bottom: 8px; }
        textarea#pixCode { display: none; }
    </style>
</head>
<body>
    <div class="container">
        <h2>Quase lá, __NOME__!</h2>
        <div class="valor-destaque">Valor: R$ __VALOR__</div>

        <div class="instruction">
            <strong>Como pagar:</strong><br>
            1. Abra o app do seu banco e escaneie o QR code abaixo (ou clique nele para copiar o código PIX).<br>
            2. Pague o valor exato de <b>R$ __VALOR__</b>.<br>
            3. Esta tela confirma o pagamento automaticamente.
        </div>

        <div class="qr-box">
            <img id="qrPix" src="data:image/png;base64,__QR__" alt="QR Code PIX" title="Clique para copiar o código PIX" onclick="copiarPix()">
        </div>
        <textarea id="pixCode" readonly>__PIX__</textarea>

        <p class="status" id="status">Aguardando pagamento...</p>

        <form id="dados">__OCULTOS__</form>

        <button type="button" class="btn-adm" onclick="document.getElementById('adm').style.display = 'block'">Pagamento por cartão ou dinheiro (Apenas ADM)</button>
        <div class="adm-box" id="adm">
            <form action="/adm-pagamento" method="POST">
                __OCULTOS__
                <input type="password" name="senha" placeholder="Senha de ADM" required>
                <button type="submit" style="background: var(--success);">Confirmar pagamento (ADM)</button>
            </form>
        </div>

        <button type="button" class="btn-voltar" onclick="cancelar()">Cancelar e voltar ao início</button>
    </div>

    <script>
        const dados = document.getElementById('dados');
        let ativo = true;

        function copiarPix() {
            const area = document.getElementById('pixCode');
            const copiadoOk = () => alert('Código PIX copiado!');
            const fallback = () => {
                area.style.display = 'block';
                area.select();
                document.execCommand('copy');
                area.style.display = 'none';
                copiadoOk();
            };
            if (navigator.clipboard && window.isSecureContext) {
                navigator.clipboard.writeText(area.value).then(copiadoOk).catch(fallback);
            } else {
                fallback();
            }
        }

        function mostrarConfirmado() {
            document.querySelector('.container').innerHTML = '<h2>Pagamento confirmado!</h2><p>Sua inscrição foi concluída. Deus te abençoe!</p>';
        }

        async function verificar() {
            if (!ativo) return;
            try {
                const resp = await fetch('/verificar', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                    body: new URLSearchParams(new FormData(dados)).toString()
                });
                const j = await resp.json();
                if (j.status === 'aprovado') {
                    ativo = false;
                    mostrarConfirmado();
                } else if (j.status === 'erro') {
                    ativo = false;
                    document.getElementById('status').textContent = j.message;
                }
            } catch (e) {
                // Falha de rede: tenta de novo no próximo ciclo
            }
        }
        setInterval(verificar, 5000);

        function cancelar() {
            ativo = false;
            fetch('/cancelar', {
                method: 'POST',
                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                body: new URLSearchParams(new FormData(dados)).toString()
            })
            .then(r => r.json())
            .then(j => { if (j.status === 'aprovado') { mostrarConfirmado(); } else { window.location.href = '/'; } })
            .catch(() => { window.location.href = '/'; });
        }
    </script>
</body>
</html>
"""

# PÁGINA DE MENSAGEM (erros e confirmação da opção ADM)
PAGINA_MENSAGEM = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <link href="https://fonts.googleapis.com/css2?family=Montserrat:wght@700;800&display=swap" rel="stylesheet">
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>__TITULO__</title>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Montserrat', sans-serif; }
        body { background: linear-gradient(-135deg, #00d5ff 0%, #ff3700 30%, #4f0099 100%); color: #3e005b; padding: 16px; display: flex; justify-content: center; align-items: center; min-height: 100vh; }
        .container { width: 100%; max-width: 480px; background: #fff; padding: 32px 24px; border-radius: 16px; text-align: center; }
        h2 { font-weight: 800; margin-bottom: 12px; font-size: 1.4rem; }
        p { font-size: 1rem; line-height: 1.5; margin-bottom: 20px; }
        a { color: #ff7926; font-weight: 600; word-break: break-all; }
    </style>
</head>
<body>
    <div class="container">
        <h2>__TITULO__</h2>
        <p>__TEXTO__</p>
        <a href="/">Voltar ao início</a>
    </div>
</body>
</html>
"""


def esc(valor) -> str:
    """Escapa texto digitado pelo usuário antes de colocar em HTML."""
    return html.escape(str(valor if valor is not None else ""), quote=True)


def hoje_iso() -> str:
    return datetime.now(FUSO_LOCAL).date().isoformat()


def calcular_valor(categoria: str, tipo: str) -> float:
    if categoria == "Kids":
        return VALOR_KIDS
    if tipo.lower().startswith("staff"):
        return VALOR_STAFF
    return VALOR_GERAL


def ler_dados(params) -> dict:
    """Lê os campos da inscrição a partir dos dados enviados pelo formulário."""
    def g(chave):
        return params.get(chave, [""])[0].strip()

    categoria = g("categoria") or "Geral"
    if categoria == "Kids":
        tipo = "Participante Kids"
        resp_nome = g("resp_nome")
        resp_tel = g("resp_tel")
        telefone = resp_tel
    else:
        tipo = g("tipo") or "Participante"
        resp_nome = ""
        resp_tel = ""
        telefone = g("telefone")
    return {
        "categoria": categoria,
        "tipo": tipo,
        "nome": g("nome"),
        "idade": g("idade"),
        "telefone": telefone,
        "igreja": g("igreja"),
        "resp_nome": resp_nome,
        "resp_tel": resp_tel,
    }


def erro_validacao(d: dict):
    if not (d["nome"] and d["igreja"] and d["idade"].isdigit() and d["telefone"]):
        return "Preencha todos os campos corretamente."
    return None


def campos_ocultos(d: dict, payment_id: str = "") -> str:
    itens = [
        ("categoria", d["categoria"]),
        ("tipo", d["tipo"]),
        ("nome", d["nome"]),
        ("idade", d["idade"]),
        ("telefone", d["telefone"]),
        ("igreja", d["igreja"]),
        ("resp_nome", d["resp_nome"]),
        ("resp_tel", d["resp_tel"]),
        ("payment_id", payment_id),
    ]
    return "".join(f'<input type="hidden" name="{k}" value="{esc(v)}">' for k, v in itens)


def salvar_inscricao(d: dict, status: str, modo: str, data_pag: str, mp_id=None):
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO inscricoes (categoria, tipo, nome, idade, telefone, igreja, responsavel_nome, responsavel_tel, status, modo_pagamento, data_pagamento, mp_payment_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (d["categoria"], d["tipo"], d["nome"], int(d["idade"]), d["telefone"], d["igreja"],
         d["resp_nome"], d["resp_tel"], status, modo, data_pag, mp_id),
    )
    conn.commit()
    conn.close()


# ---------- MERCADO PAGO ----------
def mp_chamar(metodo: str, caminho: str, corpo=None, idem: bool = False):
    if not MP_ACCESS_TOKEN:
        raise RuntimeError("MP_ACCESS_TOKEN não definido")
    headers = {
        "Authorization": f"Bearer {MP_ACCESS_TOKEN}",
        "Content-Type": "application/json",
    }
    if idem:
        headers["X-Idempotency-Key"] = str(uuid.uuid4())
    dados = json.dumps(corpo).encode("utf-8") if corpo is not None else None
    req = urllib.request.Request(MP_URL + caminho, data=dados, headers=headers, method=metodo)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def criar_pix(d: dict, valor: float):
    corpo = {
        "transaction_amount": round(valor, 2),
        "description": f"CONF56 - {d['nome']}"[:150],
        "payment_method_id": "pix",
        "payer": {"email": MP_PAYER_EMAIL, "first_name": d["nome"][:50]},
    }
    return mp_chamar("POST", "/v1/payments", corpo, idem=True)


def verificar_pagamento(d: dict, payment_id: str):
    """Consulta o Mercado Pago. Se aprovado, salva a inscrição (uma única vez).
    Retorna (status, mensagem): status é 'aprovado', 'pendente' ou 'erro'."""
    valor = calcular_valor(d["categoria"], d["tipo"])
    with _trava:
        conn = conectar()
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM inscricoes WHERE mp_payment_id = ?", (payment_id,))
        ja_salvo = cursor.fetchone()
        conn.close()
        if ja_salvo:
            return "aprovado", None

        try:
            pag = mp_chamar("GET", f"/v1/payments/{payment_id}")
        except Exception as e:
            print("Erro ao consultar Mercado Pago:", e)
            return "pendente", None

        situacao = pag.get("status")
        if situacao == "approved":
            valor_pago = float(pag.get("transaction_amount") or 0)
            if abs(valor_pago - valor) > 0.01:
                return "erro", "O valor do pagamento não confere com a inscrição. Avise a liderança do evento."
            try:
                salvar_inscricao(d, "Pendente", FORMA_PIX, hoje_iso(), mp_id=payment_id)
            except Exception as e:
                print("Erro ao salvar inscrição paga:", e)
                return "erro", f"Pagamento confirmado, mas não foi possível salvar. Avise a liderança com o código {payment_id}."
            return "aprovado", None

        if situacao in ("pending", "in_process", "authorized"):
            return "pendente", None
        return "erro", "Pagamento não aprovado. Cancele e tente novamente."


def cancelar_pagamento(payment_id: str):
    if not payment_id.isdigit():
        return
    try:
        mp_chamar("PUT", f"/v1/payments/{payment_id}", {"status": "cancelled"})
    except Exception as e:
        print("Erro ao cancelar PIX:", e)


def pagina_pagamento(d: dict, payment_id: str, qr_b64: str, qr_code: str, valor: float) -> str:
    return (
        PAGINA_PAGAMENTO
        .replace("__NOME__", esc(d["nome"]))
        .replace("__VALOR__", f"{valor:.2f}".replace(".", ","))
        .replace("__QR__", esc(qr_b64))
        .replace("__PIX__", esc(qr_code))
        .replace("__OCULTOS__", campos_ocultos(d, payment_id))
    )


def pagina_mensagem(titulo: str, texto_html: str) -> str:
    return PAGINA_MENSAGEM.replace("__TITULO__", esc(titulo)).replace("__TEXTO__", texto_html)


def senha_adm_ok(senha: str) -> bool:
    if not ADMIN_PASS:
        return False
    return hmac.compare_digest(senha.encode("utf-8"), ADMIN_PASS.encode("utf-8"))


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

    def responder_html(self, codigo: int, corpo: str):
        self.send_response(codigo)
        self.send_header("Content-type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(corpo.encode("utf-8"))

    def responder_json(self, objeto: dict):
        self.send_response(200)
        self.send_header("Content-type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(json.dumps(objeto).encode("utf-8"))

    def responder_texto(self, codigo: int, texto: str):
        self.send_response(codigo)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(texto.encode("utf-8"))

    # ---------- GET ----------
    def do_GET(self):
        parsed_path = urllib.parse.urlparse(self.path)
        path = parsed_path.path

        if path.startswith('/admin') and not self.autorizado():
            self.pedir_login()
            return

        if path == '/kids':
            self.responder_html(200, HTML_FORM_KIDS.replace("{{ALERT}}", ""))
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
                    SELECT id, categoria, tipo, nome, idade, telefone, igreja, responsavel_nome, responsavel_tel, status, data_registro, modo_pagamento, data_pagamento, comprovante_tipo
                    FROM inscricoes ORDER BY id DESC
                """)
                rows = cursor.fetchall()
                conn.close()
            except Exception:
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
                </style>
            </head>
            <body>
                <div class="header-flex">
                    <h2>Painel de Controle - Inscrições Geral & Kids</h2>
                    <a href="/admin/exportar" class="btn btn-success">📥 Exportar para CSV / Excel</a>
                </div>

                <div class="actions-bar">
                    <input type="text" id="searchInput" placeholder="Pesquisar por nome, igreja, responsável..." onkeyup="filtrarTabela()">
                </div>

                <table id="tabelaInscricoes">
                    <thead>
                        <tr>
                            <th>ID</th><th>Categoria</th><th>Tipo</th><th>Nome</th><th>Idade</th><th>Contato / Resp.</th><th>Igreja</th><th>Status</th><th>Data</th><th>Pagamento</th><th>Data do pagamento</th><th>Comprovante</th><th>Ações</th>
                        </tr>
                    </thead>
                    <tbody>"""

            if not rows:
                html_tabela += "<tr id='vazioRow'><td colspan='13' style='text-align: center; color: #64748b;'>Nenhuma inscrição cadastrada ainda.</td></tr>"
            else:
                for row in rows:
                    r_id, categoria, tipo, nome, idade, telefone, igreja, resp_nome, resp_tel, status, data_reg, modo, data_pag, comp_tipo = row

                    status_class = "status-pendente"
                    if status == "Concluído": status_class = "status-concluido"
                    elif status == "Inválido": status_class = "status-invalido"

                    cat_badge = '<span class="tag-geral">Geral</span>' if categoria == 'Geral' else '<span class="tag-kids">Kids</span>'

                    if categoria == 'Kids':
                        contato_info = f"<b>Resp:</b> {esc(resp_nome)}<br><b>Tel:</b> {esc(resp_tel)}"
                    else:
                        contato_info = f"<b>Tel:</b> {esc(telefone)}"

                    if comp_tipo:
                        comp_html = f'<a href="/admin/comprovante?id={int(r_id)}" target="_blank" rel="noopener">Ver</a><br>'
                    else:
                        comp_html = ""
                    comp_html += f'<input type="file" accept="image/*,application/pdf" onchange="enviarComprovante({int(r_id)}, this)">'

                    html_tabela += f"""
                    <tr>
                        <td>{int(r_id)}</td>
                        <td>{cat_badge}</td>
                        <td>{esc(tipo)}</td>
                        <td><b>{esc(nome)}</b></td>
                        <td>{esc(idade)} anos</td>
                        <td>{contato_info}</td>
                        <td>{esc(igreja)}</td>
                        <td>
                            <select class="status-select {status_class}" onchange="atualizarStatus({int(r_id)}, this)">
                                <option value="Pendente" {'selected' if status == 'Pendente' else ''}>Pendente</option>
                                <option value="Concluído" {'selected' if status == 'Concluído' else ''}>Concluído</option>
                                <option value="Inválido" {'selected' if status == 'Inválido' else ''}>Inválido</option>
                            </select>
                        </td>
                        <td>{esc(data_reg)}</td>
                        <td>{esc(modo or "Registro antigo")}</td>
                        <td><input type="date" value="{esc(data_pag or '')}" onchange="atualizarData({int(r_id)}, this)"></td>
                        <td>{comp_html}</td>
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
                            row.style.display = text.includes(input) ? "" : "none";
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

                    function enviarComprovante(id, input) {
                        const arquivo = input.files[0];
                        if (!arquivo) return;
                        if (arquivo.size > 100 * 1024 * 1024) {
                            alert('O arquivo passa de 100 MB.');
                            input.value = '';
                            return;
                        }
                        fetch('/admin/comprovante?id=' + id, {
                            method: 'POST',
                            headers: {
                                'Content-Type': arquivo.type || 'application/octet-stream',
                                'X-Nome-Arquivo': encodeURIComponent(arquivo.name)
                            },
                            body: arquivo
                        }).then(res => {
                            if (res.ok) location.reload();
                            else alert('Erro ao enviar comprovante (aceita somente imagem ou PDF).');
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

        elif path == '/admin/comprovante':
            rid = urllib.parse.parse_qs(parsed_path.query).get('id', [''])[0]
            if not rid.isdigit():
                self.send_response(404)
                self.end_headers()
                return
            conn = conectar()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT comprovante, comprovante_tipo, comprovante_nome FROM inscricoes WHERE id = ?",
                (rid,),
            )
            row = cursor.fetchone()
            conn.close()
            if not row or not row[0]:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-type", row[1] or "application/octet-stream")
            self.send_header("Content-Disposition", f"inline; filename*=UTF-8''{urllib.parse.quote(row[2] or 'comprovante')}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(bytes(row[0]))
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
        self.responder_html(200, HTML_FORM.replace("{{ALERT}}", ""))

    # ---------- POST ----------
    def receber_comprovante(self, query: str):
        rid = urllib.parse.parse_qs(query).get('id', [''])[0]
        tamanho = int(self.headers.get('Content-Length', 0) or 0)
        tipo = self.headers.get('Content-Type', '').split(';')[0].strip().lower()

        if not rid.isdigit():
            self.responder_texto(400, "Inscrição inválida.")
            return
        if tamanho <= 0:
            self.responder_texto(400, "Arquivo vazio.")
            return
        if tamanho > LIMITE_COMPROVANTE:
            self.responder_texto(413, "O arquivo passa de 100 MB.")
            return
        if not (tipo.startswith('image/') or tipo == 'application/pdf'):
            self.responder_texto(415, "Envie somente imagem ou PDF.")
            return

        conteudo = self.rfile.read(tamanho)
        nome = urllib.parse.unquote(self.headers.get('X-Nome-Arquivo', 'comprovante'))[:200]

        conn = conectar()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE inscricoes SET comprovante = ?, comprovante_tipo = ?, comprovante_nome = ? WHERE id = ?",
            (conteudo, tipo, nome, rid),
        )
        conn.commit()
        conn.close()
        self.responder_texto(200, "ok")

    def do_POST(self):
        if self.path.startswith('/admin') and not self.autorizado():
            self.pedir_login()
            return

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        # Upload de comprovante: corpo binário, tratado antes de decodificar o texto
        if path == '/admin/comprovante':
            self.receber_comprovante(parsed.query)
            return

        content_length = int(self.headers.get('Content-Length', 0))
        post_data = self.rfile.read(content_length).decode('utf-8')
        params = urllib.parse.parse_qs(post_data)

        if path == '/pagamento':
            d = ler_dados(params)
            erro = erro_validacao(d)
            if erro:
                alerta = f'<div class="alert alert-error">{esc(erro)}</div>'
                form = HTML_FORM_KIDS if d["categoria"] == 'Kids' else HTML_FORM
                self.responder_html(200, form.replace("{{ALERT}}", alerta))
                return

            if not MP_ACCESS_TOKEN or not MP_PAYER_EMAIL:
                print("ERRO: MP_ACCESS_TOKEN ou MP_PAYER_EMAIL não definido.")
                alerta = '<div class="alert alert-error">Pagamento temporariamente indisponível. Avise a liderança do evento.</div>'
                form = HTML_FORM_KIDS if d["categoria"] == 'Kids' else HTML_FORM
                self.responder_html(503, form.replace("{{ALERT}}", alerta))
                return

            valor = calcular_valor(d["categoria"], d["tipo"])
            try:
                pag = criar_pix(d, valor)
                transacao = pag["point_of_interaction"]["transaction_data"]
                payment_id = str(pag["id"])
                qr_code = transacao["qr_code"]
                qr_b64 = transacao["qr_code_base64"]
            except Exception as e:
                print("Erro ao criar PIX no Mercado Pago:", e)
                alerta = '<div class="alert alert-error">Não foi possível gerar o PIX agora. Tente novamente em instantes.</div>'
                form = HTML_FORM_KIDS if d["categoria"] == 'Kids' else HTML_FORM
                self.responder_html(200, form.replace("{{ALERT}}", alerta))
                return

            self.responder_html(200, pagina_pagamento(d, payment_id, qr_b64, qr_code, valor))

        elif path == '/verificar':
            d = ler_dados(params)
            payment_id = params.get('payment_id', [''])[0].strip()
            if not payment_id.isdigit() or erro_validacao(d):
                self.responder_json({"status": "erro", "message": "Dados inválidos. Volte ao início e tente novamente."})
                return
            status, mensagem = verificar_pagamento(d, payment_id)
            self.responder_json({"status": status, "message": mensagem or ""})

        elif path == '/cancelar':
            d = ler_dados(params)
            payment_id = params.get('payment_id', [''])[0].strip()
            if payment_id.isdigit() and not erro_validacao(d):
                # Antes de cancelar, confere se o PIX já foi pago para não perder a inscrição
                status, _ = verificar_pagamento(d, payment_id)
                if status == "aprovado":
                    self.responder_json({"status": "aprovado"})
                    return
                cancelar_pagamento(payment_id)
            self.responder_json({"status": "cancelado"})

        elif path == '/adm-pagamento':
            d = ler_dados(params)
            payment_id = params.get('payment_id', [''])[0].strip()
            senha = params.get('senha', [''])[0]

            if not senha_adm_ok(senha):
                self.responder_html(200, pagina_mensagem(
                    "Senha incorreta",
                    'Senha incorreta. Se você não faz parte da equipe de inscrição, entre em contato conosco. '
                    f'Acesse o Instagram da nossa igreja: <a href="{INSTAGRAM}" target="_blank" rel="noopener">{INSTAGRAM}</a>',
                ))
                return

            if erro_validacao(d):
                self.responder_html(200, pagina_mensagem("Dados incompletos", "Volte ao início e preencha o formulário novamente."))
                return

            if payment_id.isdigit():
                cancelar_pagamento(payment_id)
            try:
                salvar_inscricao(d, "Concluído", FORMA_ADM, hoje_iso())
            except Exception as e:
                print("Erro ao salvar inscrição ADM:", e)
                self.responder_html(500, pagina_mensagem("Erro", "Não foi possível salvar a inscrição. Tente novamente em instantes."))
                return
            self.responder_html(200, pagina_mensagem("Inscrição confirmada!", "Pagamento confirmado pela equipe. Deus te abençoe!"))

        elif path == '/admin/status':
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

        elif path == '/admin/excluir':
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

        elif path == '/admin/data':
            r_id = params.get('id', [''])[0].strip()
            nova_data = params.get('data_pagamento', [''])[0].strip()

            try:
                data_ok = datetime.fromisoformat(nova_data).date().isoformat()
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

        else:
            self.send_response(404)
            self.end_headers()


if __name__ == '__main__':
    init_db()

    if not ADMIN_PASS:
        print("AVISO: ADMIN_PASS não definida. O painel /admin e a opção ADM ficarão bloqueados.")
    if not MP_ACCESS_TOKEN:
        print("AVISO: MP_ACCESS_TOKEN não definida. O pagamento PIX não funcionará.")
    if not MP_PAYER_EMAIL:
        print("AVISO: MP_PAYER_EMAIL não definida. O pagamento PIX não funcionará.")

    port = int(os.environ.get("PORT", 8080))
    server_address = ('', port)
    httpd = ThreadingHTTPServer(server_address, SimpleServer)
    print(f"Servidor rodando na porta {port}...")
    httpd.serve_forever()
