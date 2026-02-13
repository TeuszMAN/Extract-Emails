# Extrator de Emails Gmail + Ollama

Script para ler emails do Gmail via IMAP e extrair dados estruturados usando um modelo local no Ollama.

## 1) Pré-requisitos

- Python 3.10+
- Ollama rodando localmente
- Modelo baixado no Ollama (ex: `llama3`)
- Gmail com **IMAP habilitado**
- **Senha de app** do Google (não use sua senha normal)

## 2) Instalação

No terminal, dentro desta pasta:

```bash
pip install -r requirements.txt
```

## 3) Rodar o Ollama

Exemplo:

```bash
ollama run llama3
```

Ou só garanta que o serviço está ativo em `http://localhost:11434`.

## 4) Execução

### Opção A: informar credenciais por argumento

```bash
python gmail_ollama_extrator.py --email-address seuemail@gmail.com --app-password "SENHA_DE_APP" --model llama3 --search UNSEEN --limit 10
```

### Opção A.1: com proxy corporativo (quando a porta 993 é bloqueada)

```bash
python gmail_ollama_extrator.py --email-address seuemail@gmail.com --app-password "SENHA_DE_APP" --model llama3 --imap-proxy "http://usuario:senha@proxy.empresa.local:3128"
```

### Opção B: usar variáveis de ambiente

```bash
set GMAIL_EMAIL=seuemail@gmail.com
set GMAIL_APP_PASSWORD=SENHA_DE_APP
set IMAP_PROXY=http://usuario:senha@proxy.empresa.local:3128
python gmail_ollama_extrator.py --model llama3
```

## 5) Saídas

- `resultado_emails.json`
- `resultado_emails.csv`

## 6) Campos extraídos pela IA

O script pede para a IA retornar JSON com:

- `tipo_solicitacao`
- `paciente` (`nome`, `endereco`, `ponto_embarque`, `cpf`, `cns`, `fone`, `data_nascimento`, `idade`)
- `agendamento` (`data_atendimento`, `horario_atendimento`, `destino`, `endereco_destino`, `tratamento_diagnostico`, `tipo_transporte`, `usa_oxigenio`, `observacao`)
- `acompanhante` (`nome`, `cpf`, `data_nascimento`)
- `confianca`

## 7) Observações

- O filtro IMAP padrão é `UNSEEN` (não lidos).
- Para processar tudo, use `--search ALL`.
- O corpo do email é truncado por padrão em `7000` caracteres (`--max-chars`).
- Se aparecer timeout em `imap.gmail.com:993`, a rede está bloqueando IMAP direto. Use `--imap-proxy` ou peça liberação da porta 993.
