import argparse
import base64
import csv
import datetime as dt
import email
import imaplib
import json
import os
import re
import socket
import ssl
import unicodedata
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime
from getpass import getpass
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

import requests


def decode_mime_header(raw_value: Optional[str]) -> str:
    if not raw_value:
        return ""
    parts = decode_header(raw_value)
    decoded = []
    for value, encoding in parts:
        if isinstance(value, bytes):
            decoded.append(value.decode(encoding or "utf-8", errors="replace"))
        else:
            decoded.append(value)
    return "".join(decoded).strip()


def html_to_text(html: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", html, flags=re.IGNORECASE)
    text = re.sub(r"</p>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def extract_body(message: Message) -> str:
    if message.is_multipart():
        plain_parts = []
        html_parts = []
        for part in message.walk():
            content_type = (part.get_content_type() or "").lower()
            disposition = str(part.get("Content-Disposition", "")).lower()
            if "attachment" in disposition:
                continue

            payload = part.get_payload(decode=True)
            if payload is None:
                continue

            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")

            if content_type == "text/plain":
                plain_parts.append(decoded)
            elif content_type == "text/html":
                html_parts.append(decoded)

        if plain_parts:
            return "\n".join(plain_parts).strip()
        if html_parts:
            return html_to_text("\n".join(html_parts))
        return ""

    payload = message.get_payload(decode=True)
    if payload is None:
        return ""

    charset = message.get_content_charset() or "utf-8"
    text = payload.decode(charset, errors="replace")
    if (message.get_content_type() or "").lower() == "text/html":
        return html_to_text(text)
    return text.strip()


def parse_email_message(raw_email: bytes) -> Dict[str, Any]:
    msg = email.message_from_bytes(raw_email)

    subject = decode_mime_header(msg.get("Subject"))
    sender = decode_mime_header(msg.get("From"))
    to = decode_mime_header(msg.get("To"))
    date_raw = msg.get("Date")

    date_iso = ""
    if date_raw:
        try:
            date_iso = parsedate_to_datetime(date_raw).isoformat()
        except (TypeError, ValueError):
            date_iso = date_raw

    body = extract_body(msg)

    return {
        "subject": subject,
        "from": sender,
        "to": to,
        "date": date_iso,
        "body": body,
    }


def clean_json_text(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def empty_transport_schema() -> Dict[str, Any]:
    return {
        "tipo_solicitacao": "transporte",
        "paciente": {
            "nome": None,
            "endereco": None,
            "ponto_embarque": None,
            "cpf": None,
            "cns": None,
            "fone": None,
            "data_nascimento": None,
            "idade": None,
        },
        "agendamento": {
            "data_atendimento": None,
            "horario_atendimento": None,
            "destino": None,
            "endereco_destino": None,
            "tratamento_diagnostico": None,
            "tipo_transporte": None,
            "usa_oxigenio": None,
            "observacao": None,
        },
        "acompanhante": {
            "nome": None,
            "cpf": None,
            "data_nascimento": None,
        },
        "confianca": None,
    }


def normalize_label(text: str) -> str:
    cleaned = unicodedata.normalize("NFKD", text)
    cleaned = "".join(ch for ch in cleaned if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^A-Za-z0-9 ]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned.upper()


def parse_transport_fields_from_body(body: str) -> Dict[str, Any]:
    result = empty_transport_schema()
    section = ""

    patient_map = {
        "NOME": "nome",
        "ENDERECO": "endereco",
        "PONTO DE EMBARQUE": "ponto_embarque",
        "CPF": "cpf",
        "CNS": "cns",
        "FONE": "fone",
        "DATA NASCIMENTO": "data_nascimento",
        "IDADE": "idade",
    }
    attendance_map = {
        "DATA DO ATENDIMENTO": "data_atendimento",
        "HORARIO ATENDIMENTO": "horario_atendimento",
        "DESTINO": "destino",
        "ENDERECO DESTINO": "endereco_destino",
        "TRATAMENTO DIAGNOSTICO": "tratamento_diagnostico",
        "TIPO TRANSPORTE": "tipo_transporte",
        "USA OXIGENIO": "usa_oxigenio",
        "OBSERVACAO": "observacao",
    }
    companion_map = {
        "NOME": "nome",
        "CPF": "cpf",
        "DATA NASCIMENTO": "data_nascimento",
    }

    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        normalized_line = normalize_label(line)

        if "DADOS DO PACIENTE" in normalized_line:
            section = "paciente"
            continue
        if "DADOS DO ATENDIMENTO" in normalized_line:
            section = "agendamento"
            continue
        if "DADOS DO ACOMPANHANTE" in normalized_line:
            section = "acompanhante"
            continue

        key = ""
        value = ""

        if ":" in line:
            left, right = line.split(":", 1)
            key = normalize_label(left)
            value = right.strip(" \t-")
        elif section == "agendamento" and normalized_line.startswith("USA OXIGENIO"):
            key = "USA OXIGENIO"
            value = re.sub(r"^USA\s+OXIGENIO\s*(\(.*?\))?", "", normalized_line).strip(" -:\t")

        if not key:
            continue

        if section == "paciente" and key in patient_map and value:
            result["paciente"][patient_map[key]] = value
        elif section == "agendamento":
            map_key = None
            if key in attendance_map:
                map_key = attendance_map[key]
            elif key.startswith("TIPO TRANSPORTE"):
                map_key = "tipo_transporte"
            elif key.startswith("USA OXIGENIO"):
                map_key = "usa_oxigenio"

            if map_key and value:
                result["agendamento"][map_key] = value
        elif section == "acompanhante" and key in companion_map and value:
            result["acompanhante"][companion_map[key]] = value

    return result


def call_ollama(
    ollama_url: str,
    model: str,
    email_data: Dict[str, Any],
    draft_data: Dict[str, Any],
    timeout: int = 120,
) -> Dict[str, Any]:
    schema_instruction = empty_transport_schema()

    prompt = (
        "Extraia informações estruturadas de transporte de paciente do email abaixo. "
        "Responda SOMENTE em JSON válido, sem markdown e sem texto adicional.\n\n"
        "Regras:\n"
        "1) Foque em dados do paciente, dados do agendamento/atendimento e dados do acompanhante.\n"
        "2) Se um campo não existir, retorne null.\n"
        "3) Preserve exatamente os valores encontrados no email.\n"
        "4) Retorne o campo confianca entre 0 e 1.\n\n"
        f"Schema esperado:\n{json.dumps(schema_instruction, ensure_ascii=False, indent=2)}\n\n"
        f"Rascunho extraído por regex (use para ajudar):\n{json.dumps(draft_data, ensure_ascii=False, indent=2)}\n\n"
        f"Email:\n{json.dumps(email_data, ensure_ascii=False)}"
    )

    payload = {
        "model": model,
        "format": "json",
        "stream": False,
        "messages": [
            {
                "role": "system",
                "content": "Você é um extrator de dados. Retorne apenas JSON válido.",
            },
            {"role": "user", "content": prompt},
        ],
    }

    response = requests.post(
        f"{ollama_url.rstrip('/')}/api/chat",
        json=payload,
        timeout=timeout,
    )
    response.raise_for_status()

    content = response.json().get("message", {}).get("content", "{}").strip()
    content = clean_json_text(content)

    try:
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            return draft_data
        return parsed
    except json.JSONDecodeError:
        fallback = draft_data.copy()
        fallback["erro"] = "Nao foi possivel decodificar JSON do Ollama."
        fallback["resposta_bruta"] = content
        return fallback


def parse_proxy_url(proxy_url: str) -> Dict[str, Any]:
    parsed = urlparse(proxy_url)
    if not parsed.hostname or not parsed.port:
        raise ValueError("Proxy invalido. Use formato: http://usuario:senha@host:porta")

    return {
        "host": parsed.hostname,
        "port": parsed.port,
        "username": unquote(parsed.username) if parsed.username else None,
        "password": unquote(parsed.password) if parsed.password else None,
    }


class IMAP4SSLViaHttpProxy(imaplib.IMAP4_SSL):
    def __init__(
        self,
        host: str,
        port: int,
        proxy: Dict[str, Any],
        timeout: Optional[int] = None,
    ) -> None:
        self._proxy = proxy
        ssl_context = ssl.create_default_context()
        super().__init__(host=host, port=port, ssl_context=ssl_context, timeout=timeout)

    def _create_socket(self, timeout: Optional[int]):
        sock = socket.create_connection(
            (self._proxy["host"], int(self._proxy["port"])),
            timeout=timeout,
        )

        auth_header = ""
        username = self._proxy.get("username")
        password = self._proxy.get("password")
        if username and password:
            raw = f"{username}:{password}".encode("utf-8")
            encoded = base64.b64encode(raw).decode("ascii")
            auth_header = f"Proxy-Authorization: Basic {encoded}\r\n"

        connect_request = (
            f"CONNECT {self.host}:{self.port} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            f"Proxy-Connection: Keep-Alive\r\n"
            f"{auth_header}"
            "\r\n"
        )
        sock.sendall(connect_request.encode("utf-8"))

        response = b""
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                break
            response += chunk

        status_line = response.split(b"\r\n", 1)[0].decode("utf-8", errors="replace")
        if " 200 " not in status_line:
            raise RuntimeError(
                f"Proxy nao abriu tunel para IMAP. Resposta: {status_line}"
            )

        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


def connect_imap(
    email_address: str,
    app_password: str,
    imap_server: str,
    timeout: int = 40,
    imap_port: int = 993,
    proxy_url: Optional[str] = None,
) -> imaplib.IMAP4_SSL:
    if proxy_url:
        proxy = parse_proxy_url(proxy_url)
        mail = IMAP4SSLViaHttpProxy(
            host=imap_server,
            port=imap_port,
            proxy=proxy,
            timeout=timeout,
        )
    else:
        mail = imaplib.IMAP4_SSL(imap_server, imap_port, timeout=timeout)

    mail.login(email_address, app_password)
    return mail


def fetch_email_ids(mail: imaplib.IMAP4_SSL, mailbox: str, search_criteria: str) -> List[bytes]:
    status, _ = mail.select(mailbox)
    if status != "OK":
        raise RuntimeError(f"Nao foi possivel abrir mailbox: {mailbox}")

    status, data = mail.search(None, search_criteria)
    if status != "OK":
        raise RuntimeError("Falha ao buscar emails")

    ids = data[0].split()
    return ids


def fetch_raw_email(mail: imaplib.IMAP4_SSL, email_id: bytes) -> bytes:
    status, data = mail.fetch(email_id, "(RFC822)")
    if status != "OK" or not data or not isinstance(data[0], tuple):
        raise RuntimeError(f"Falha ao baixar email {email_id.decode(errors='ignore')}")
    return data[0][1]


def save_json(path: str, records: List[Dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)


def save_csv(path: str, records: List[Dict[str, Any]]) -> None:
    headers = [
        "id",
        "subject",
        "from",
        "to",
        "date",
        "tipo_solicitacao",
        "confianca",
        "paciente_nome",
        "paciente_endereco",
        "paciente_ponto_embarque",
        "paciente_cpf",
        "paciente_cns",
        "paciente_fone",
        "paciente_data_nascimento",
        "paciente_idade",
        "agendamento_data_atendimento",
        "agendamento_horario_atendimento",
        "agendamento_destino",
        "agendamento_endereco_destino",
        "agendamento_tratamento_diagnostico",
        "agendamento_tipo_transporte",
        "agendamento_usa_oxigenio",
        "agendamento_observacao",
        "acompanhante_nome",
        "acompanhante_cpf",
        "acompanhante_data_nascimento",
    ]

    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()

        for row in records:
            extracted = row.get("extraido", {})
            paciente = extracted.get("paciente", {}) if isinstance(extracted, dict) else {}
            agendamento = extracted.get("agendamento", {}) if isinstance(extracted, dict) else {}
            acompanhante = extracted.get("acompanhante", {}) if isinstance(extracted, dict) else {}

            writer.writerow(
                {
                    "id": row.get("id", ""),
                    "subject": row.get("email", {}).get("subject", ""),
                    "from": row.get("email", {}).get("from", ""),
                    "to": row.get("email", {}).get("to", ""),
                    "date": row.get("email", {}).get("date", ""),
                    "tipo_solicitacao": extracted.get("tipo_solicitacao", "") if isinstance(extracted, dict) else "",
                    "confianca": extracted.get("confianca", "") if isinstance(extracted, dict) else "",
                    "paciente_nome": paciente.get("nome", "") if isinstance(paciente, dict) else "",
                    "paciente_endereco": paciente.get("endereco", "") if isinstance(paciente, dict) else "",
                    "paciente_ponto_embarque": paciente.get("ponto_embarque", "") if isinstance(paciente, dict) else "",
                    "paciente_cpf": paciente.get("cpf", "") if isinstance(paciente, dict) else "",
                    "paciente_cns": paciente.get("cns", "") if isinstance(paciente, dict) else "",
                    "paciente_fone": paciente.get("fone", "") if isinstance(paciente, dict) else "",
                    "paciente_data_nascimento": paciente.get("data_nascimento", "") if isinstance(paciente, dict) else "",
                    "paciente_idade": paciente.get("idade", "") if isinstance(paciente, dict) else "",
                    "agendamento_data_atendimento": agendamento.get("data_atendimento", "") if isinstance(agendamento, dict) else "",
                    "agendamento_horario_atendimento": agendamento.get("horario_atendimento", "") if isinstance(agendamento, dict) else "",
                    "agendamento_destino": agendamento.get("destino", "") if isinstance(agendamento, dict) else "",
                    "agendamento_endereco_destino": agendamento.get("endereco_destino", "") if isinstance(agendamento, dict) else "",
                    "agendamento_tratamento_diagnostico": agendamento.get("tratamento_diagnostico", "") if isinstance(agendamento, dict) else "",
                    "agendamento_tipo_transporte": agendamento.get("tipo_transporte", "") if isinstance(agendamento, dict) else "",
                    "agendamento_usa_oxigenio": agendamento.get("usa_oxigenio", "") if isinstance(agendamento, dict) else "",
                    "agendamento_observacao": agendamento.get("observacao", "") if isinstance(agendamento, dict) else "",
                    "acompanhante_nome": acompanhante.get("nome", "") if isinstance(acompanhante, dict) else "",
                    "acompanhante_cpf": acompanhante.get("cpf", "") if isinstance(acompanhante, dict) else "",
                    "acompanhante_data_nascimento": acompanhante.get("data_nascimento", "") if isinstance(acompanhante, dict) else "",
                }
            )


def process_inbox(args: argparse.Namespace) -> None:
    app_password = args.app_password or os.getenv("GMAIL_APP_PASSWORD")
    email_address = args.email_address or os.getenv("GMAIL_EMAIL")

    if not email_address:
        raise ValueError("Informe seu email com --email-address ou variavel GMAIL_EMAIL")

    if not app_password:
        app_password = getpass("Digite sua senha de app do Gmail: ")

    proxy_url = args.imap_proxy or os.getenv("IMAP_PROXY") or os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")

    print("Conectando no Gmail...")
    try:
        mail = connect_imap(
            email_address=email_address,
            app_password=app_password,
            imap_server=args.imap_server,
            timeout=args.imap_timeout,
            imap_port=args.imap_port,
            proxy_url=proxy_url,
        )
    except TimeoutError as exc:
        raise RuntimeError(
            "Timeout ao conectar no IMAP. A rede provavelmente bloqueia saida para imap.gmail.com:993. "
            "Use --imap-proxy (ou IMAP_PROXY) com proxy HTTP corporativo ou libere a porta 993 no firewall."
        ) from exc

    try:
        email_ids = fetch_email_ids(mail, args.mailbox, args.search)
        if args.limit > 0:
            email_ids = email_ids[-args.limit :]

        print(f"Emails encontrados: {len(email_ids)}")

        all_records: List[Dict[str, Any]] = []
        for idx, email_id in enumerate(email_ids, start=1):
            raw = fetch_raw_email(mail, email_id)
            parsed = parse_email_message(raw)

            body_preview = (parsed.get("body") or "")[: args.max_chars]
            draft_data = parse_transport_fields_from_body(body_preview)
            structured = call_ollama(
                ollama_url=args.ollama_url,
                model=args.model,
                email_data={
                    "subject": parsed.get("subject"),
                    "from": parsed.get("from"),
                    "to": parsed.get("to"),
                    "date": parsed.get("date"),
                    "body": body_preview,
                },
                draft_data=draft_data,
                timeout=args.timeout,
            )

            record = {
                "id": email_id.decode(errors="ignore"),
                "processado_em": dt.datetime.now().isoformat(),
                "email": parsed,
                "extraido": structured,
            }
            all_records.append(record)
            print(f"[{idx}/{len(email_ids)}] OK -> {parsed.get('subject', '(sem assunto)')}")

        save_json(args.output_json, all_records)
        save_csv(args.output_csv, all_records)
        print(f"\nJSON salvo em: {args.output_json}")
        print(f"CSV salvo em: {args.output_csv}")

    finally:
        mail.logout()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ler emails do Gmail e extrair dados estruturados com Ollama."
    )
    parser.add_argument("--email-address", help="Seu email Gmail")
    parser.add_argument("--app-password", help="Senha de app do Gmail")
    parser.add_argument("--imap-server", default="imap.gmail.com", help="Servidor IMAP")
    parser.add_argument("--imap-port", type=int, default=993, help="Porta do servidor IMAP")
    parser.add_argument("--imap-timeout", type=int, default=40, help="Timeout da conexao IMAP (segundos)")
    parser.add_argument(
        "--imap-proxy",
        help="Proxy HTTP para IMAP, ex: http://usuario:senha@proxy.empresa.local:3128",
    )
    parser.add_argument("--mailbox", default="INBOX", help="Caixa de email")
    parser.add_argument("--search", default="UNSEEN", help='Filtro IMAP (ex: ALL, UNSEEN, FROM "x")')
    parser.add_argument("--limit", type=int, default=20, help="Quantidade maxima de emails")
    parser.add_argument("--model", default="llama3", help="Modelo do Ollama")
    parser.add_argument("--ollama-url", default="http://localhost:11434", help="URL do Ollama")
    parser.add_argument("--timeout", type=int, default=120, help="Timeout da chamada ao Ollama")
    parser.add_argument(
        "--max-chars",
        type=int,
        default=7000,
        help="Quantidade maxima de caracteres do corpo enviada para IA",
    )
    parser.add_argument(
        "--output-json",
        default="resultado_emails.json",
        help="Arquivo de saida JSON",
    )
    parser.add_argument(
        "--output-csv",
        default="resultado_emails.csv",
        help="Arquivo de saida CSV",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    process_inbox(args)


if __name__ == "__main__":
    main()
