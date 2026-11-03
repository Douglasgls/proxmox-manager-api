#!/bin/bash
set -e

# ============================================================
# CONFIGURAÇÃO DA CLOUD LOCAL (Altere o IP abaixo facilmente)
# ============================================================
LOCAL_CLOUD_IP="${LOCAL_CLOUD_IP:-192.168.0.181}"
CLOUD_URL="https://${LOCAL_CLOUD_IP}/api"

# ============================================================
# Configuração da aplicação (Single Server Deployment)
# ============================================================

APP_NAME="agent-proxmox"

APP_DIR="/opt/$APP_NAME"
CONFIG_DIR="/etc/$APP_NAME"

BACKEND_DIR="$APP_DIR/backend"
FRONTEND_DIR="$BACKEND_DIR/static"

BACKEND_REPO="https://github.com/Douglasgls/proxmox-manager-api.git"
FRONTEND_RELEASE_URL="https://github.com/Douglasgls/proxmox-manager-app/releases/latest/download/dist.zip"

BACKEND_SERVICE="agent-proxmox.service"

BACKEND_PORT="8000"

DB_NAME="agent_proxmox"
DB_USER="agent_proxmox"

DB_CONFIG_FILE="$CONFIG_DIR/database.env"
BACKEND_CONFIG_FILE="$CONFIG_DIR/backend.env"

# ============================================================
# Funções Utilitárias Base
# ============================================================

log() {
    echo -e "\n[INFO] $1"
}

warn() {
    echo -e "\n[AVISO] $1"
}

error() {
    echo -e "\n[ERRO] $1"
    exit 1
}

check_root() {
    if [ "$EUID" -ne 0 ]; then
        error "Este script precisa ser executado como root (use sudo)."
    fi
}

check_os() {
    if ! grep -q -E "Debian|Proxmox|Ubuntu" /etc/os-release; then
        error "Este script foi feito para rodar em Debian / Proxmox VE."
    fi
}

prepare_directories() {
    log "Preparando diretórios base em $APP_DIR..."
    mkdir -p "$APP_DIR"
    mkdir -p "$CONFIG_DIR"
    chmod 750 "$CONFIG_DIR"
}

get_server_ip() {
    SERVER_IP=$(hostname -I | awk '{print $1}')

    if [ -z "$SERVER_IP" ]; then
        error "Não foi possível identificar o IP do servidor."
    fi

    log "IP do servidor Proxmox detectado: $SERVER_IP"
    log "Cloud Local configurada para:     $CLOUD_URL"
}

# ============================================================
# Certificados TLS da Cloud Local (Caddy Root CA)
# ============================================================

configure_local_ca() {
    log "Verificando certificado Root CA da Cloud Local ($LOCAL_CLOUD_IP)..."

    # Se o usuário copiou o caddy-root.crt para a pasta atual ou /tmp, instala automaticamente
    if [ -f "./caddy-root.crt" ]; then
        log "Certificado ./caddy-root.crt encontrado no diretório atual. Copiando para /usr/local/share/ca-certificates/..."
        cp "./caddy-root.crt" /usr/local/share/ca-certificates/caddy-root.crt
    elif [ -f "/tmp/caddy-root.crt" ]; then
        log "Certificado /tmp/caddy-root.crt encontrado. Copiando para /usr/local/share/ca-certificates/..."
        cp "/tmp/caddy-root.crt" /usr/local/share/ca-certificates/caddy-root.crt
    fi

    if [ -f "/usr/local/share/ca-certificates/caddy-root.crt" ]; then
        log "Atualizando cadeia de certificados do sistema (update-ca-certificates)..."
        update-ca-certificates
    else
        warn "O arquivo 'caddy-root.crt' ainda não está em /usr/local/share/ca-certificates/."
        warn "Lembre-se de copiá-lo da máquina da Cloud Local:"
        warn "  scp docker/certs/caddy-root.crt root@$SERVER_IP:/usr/local/share/ca-certificates/ && ssh root@$SERVER_IP update-ca-certificates"
    fi
}

# ============================================================
# PostgreSQL
# ============================================================

install_database() {
    log "Instalando PostgreSQL e dependências básicas..."
    # '|| true' previne que o script aborte caso repositórios do Proxmox Enterprise estejam sem licença e deem erro de GPG/Update
    apt-get update || true
    apt-get install -y postgresql postgresql-client openssl curl git unzip python3 ca-certificates
    log "PostgreSQL e dependências instaladas."
}

init_database() {
    log "Iniciando PostgreSQL..."
    systemctl enable postgresql
    systemctl start postgresql

    if ! systemctl is-active --quiet postgresql; then
        error "Não foi possível iniciar o PostgreSQL."
    fi
    log "PostgreSQL está em execução."
}

create_database_user() {
    log "Configurando usuário do PostgreSQL..."

    if runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'" | grep -q 1; then
        log "Usuário '$DB_USER' já existe."
        if [ ! -f "$DB_CONFIG_FILE" ]; then
            log "Aviso: Usuário existe, mas o arquivo de configuração não foi encontrado. Gerando nova senha..."
            DB_PASS=$(openssl rand -base64 32 | tr -dc 'a-zA-Z0-9' | head -c 24)
            runuser -u postgres -- psql -c "ALTER USER $DB_USER WITH PASSWORD '$DB_PASS';"
            
            cat > "$DB_CONFIG_FILE" <<EOF
DATABASE_URL=postgresql+psycopg://$DB_USER:$DB_PASS@127.0.0.1:5432/$DB_NAME
EOF
            chmod 600 "$DB_CONFIG_FILE"
            log "Senha resetada e arquivo de configuração recriado."
        fi
        return
    fi

    DB_PASSWORD=$(openssl rand -hex 32)
    log "Criando usuário '$DB_USER'..."

    runuser -u postgres -- psql -c "CREATE USER $DB_USER WITH PASSWORD '$DB_PASSWORD';"

    cat > "$DB_CONFIG_FILE" <<EOF
DATABASE_URL=postgresql+psycopg://$DB_USER:$DB_PASSWORD@127.0.0.1:5432/$DB_NAME
EOF

    chmod 600 "$DB_CONFIG_FILE"
    log "Usuário criado."
}

create_database() {
    log "Configurando banco de dados..."

    if runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1; then
        log "Banco '$DB_NAME' já existe."
        return
    fi

    runuser -u postgres -- createdb -O "$DB_USER" "$DB_NAME"
    log "Banco '$DB_NAME' criado."
}

grant_permissions() {
    log "Configurando permissões do Banco..."
    runuser -u postgres -- psql -d "$DB_NAME" -c "GRANT ALL PRIVILEGES ON DATABASE $DB_NAME TO $DB_USER;"
    runuser -u postgres -- psql -d "$DB_NAME" -c "GRANT ALL ON SCHEMA public TO $DB_USER;"
    log "Permissões configuradas."
}

check_database() {
    log "Verificando banco de dados..."

    if ! systemctl is-active --quiet postgresql; then
        error "PostgreSQL não está em execução."
    fi

    if ! runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1; then
        error "Banco '$DB_NAME' não encontrado."
    fi

    if ! runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'" | grep -q 1; then
        error "Usuário '$DB_USER' não encontrado."
    fi

    log "Banco de dados verificado com sucesso."
}

install_database_stack() {
    log "========================================="
    log "Configurando PostgreSQL"
    log "========================================="
    install_database
    init_database
    create_database_user
    create_database
    grant_permissions
    check_database
    log "PostgreSQL configurado com sucesso."
}

# ============================================================
# Backend (FastAPI / Agent)
# ============================================================

generate_backend_config() {
    log "Gerando/atualizando configuração do backend para Cloud Local ($CLOUD_URL)..."

    if [ ! -f "$DB_CONFIG_FILE" ]; then
        error "Arquivo $DB_CONFIG_FILE não encontrado."
    fi

    source "$DB_CONFIG_FILE"

    if [ -z "$DATABASE_URL" ]; then
        error "DATABASE_URL não foi encontrada."
    fi

    # Se o arquivo já existir (ex: instalação prévia), apenas atualiza a CLOUD_URL e variáveis de certificado
    if [ -f "$BACKEND_CONFIG_FILE" ]; then
        log "Configuração do backend já existe. Atualizando CLOUD_URL para $CLOUD_URL..."
        if grep -q "^CLOUD_URL=" "$BACKEND_CONFIG_FILE"; then
            sed -i "s|^CLOUD_URL=.*|CLOUD_URL=$CLOUD_URL|g" "$BACKEND_CONFIG_FILE"
        else
            echo "CLOUD_URL=$CLOUD_URL" >> "$BACKEND_CONFIG_FILE"
        fi

        if ! grep -q "^SSL_CERT_FILE=" "$BACKEND_CONFIG_FILE"; then
            echo "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt" >> "$BACKEND_CONFIG_FILE"
        fi

        if ! grep -q "^REQUESTS_CA_BUNDLE=" "$BACKEND_CONFIG_FILE"; then
            echo "REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt" >> "$BACKEND_CONFIG_FILE"
        fi

        log "Configuração existente atualizada com sucesso."
        return
    fi

    AGENT_ENCRYPTION_KEY=$(python3 - <<'PY'
import base64
import os
print(base64.urlsafe_b64encode(os.urandom(32)).decode())
PY
)

    if [ -z "$AGENT_ENCRYPTION_KEY" ]; then
        error "Não foi possível gerar AGENT_ENCRYPTION_KEY."
    fi

    CLOUD_ENCRYPTION_KEY=$(python3 - <<'PY'
import base64
import os
print(base64.urlsafe_b64encode(os.urandom(32)).decode())
PY
)

    if [ -z "$CLOUD_ENCRYPTION_KEY" ]; then
        error "Não foi possível gerar CLOUD_ENCRYPTION_KEY."
    fi

    JWT_SECRET_KEY=$(openssl rand -hex 64)

    cat > "$BACKEND_CONFIG_FILE" <<EOF
# Banco de dados
DATABASE_URL=$DATABASE_URL

# Criptografia interna e Nuvem
AGENT_ENCRYPTION_KEY=$AGENT_ENCRYPTION_KEY
CLOUD_ENCRYPTION_KEY=$CLOUD_ENCRYPTION_KEY

# Conexão com o Painel de Controle Cloud Local
CLOUD_URL=$CLOUD_URL

# Usa o bundle de certificados do sistema (necessário para confiar no caddy-root.crt local)
SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt

# JWT
JWT_SECRET_KEY=$JWT_SECRET_KEY
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=7
EOF

    chmod 600 "$BACKEND_CONFIG_FILE"
    log "Configuração do backend criada apontando para $CLOUD_URL."
}

install_uv() {
    log "Verificando uv..."
    
    # O systemd espera o uv sempre em /usr/local/bin/uv
    if [ -x "/usr/local/bin/uv" ]; then
        log "uv já está instalado no diretório global esperado."
        return
    fi

    if command -v uv >/dev/null 2>&1; then
        UV_PATH=$(command -v uv)
        log "uv encontrado em $UV_PATH. Copiando para /usr/local/bin/uv..."
        install -m 0755 "$UV_PATH" /usr/local/bin/uv
        return
    fi

    log "Instalando uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    
    if [ -x /root/.local/bin/uv ]; then
        install -m 0755 /root/.local/bin/uv /usr/local/bin/uv
    fi

    if [ ! -x /usr/local/bin/uv ]; then
        error "Não foi possível colocar o uv em /usr/local/bin/uv."
    fi
    
    log "uv instalado com sucesso."
}

clone_backend() {
    log "Preparando backend..."
    if [ -d "$BACKEND_DIR/.git" ]; then
        log "Backend já existe. Forçando atualização para garantir estado limpo..."
        cd "$BACKEND_DIR"
        git fetch --all
        git reset --hard origin/main
    else
        if [ -d "$BACKEND_DIR" ]; then
            log "Diretório do backend existe mas não é um repositório git. Recriando..."
            rm -rf "$BACKEND_DIR"
        fi
        git clone "$BACKEND_REPO" "$BACKEND_DIR"
    fi
    log "Backend disponível em $BACKEND_DIR."
}

install_backend_dependencies() {
    log "Instalando dependências do backend..."
    cd "$BACKEND_DIR"
    /usr/local/bin/uv python install 3.13
    /usr/local/bin/uv sync --python 3.13
    log "Dependências instaladas."
}

run_database_migrations() {
    log "Executando migrations..."
    cd "$BACKEND_DIR"
    set -a
    source "$BACKEND_CONFIG_FILE"
    set +a
    /usr/local/bin/uv run alembic upgrade head
    log "Migrations executadas com sucesso."
}

# ============================================================
# Frontend Estático
# ============================================================

install_frontend() {
    log "Instalando Frontend Estático..."
    mkdir -p "$FRONTEND_DIR"
    
    log "Fazendo download do artefato mais recente do frontend..."
    if ! curl -fsSL "$FRONTEND_RELEASE_URL" -o /tmp/dist.zip; then
        error "Falha ao baixar o arquivo frontend. A URL pode estar incorreta ou a release não possui o arquivo."
    fi
    
    # Extrair os arquivos para uma pasta temporária para resolver o problema da pasta 'dist' interna
    rm -rf /tmp/frontend_extract
    unzip -o /tmp/dist.zip -d /tmp/frontend_extract/ > /dev/null
    
    # O ZIP do vite joga os arquivos dentro de uma subpasta 'dist'. Precisamos mover apenas o conteúdo.
    if [ -d "/tmp/frontend_extract/dist" ]; then
        cp -r /tmp/frontend_extract/dist/* "$FRONTEND_DIR/"
    else
        cp -r /tmp/frontend_extract/* "$FRONTEND_DIR/"
    fi
    
    rm -rf /tmp/frontend_extract /tmp/dist.zip
}

# ============================================================
# Serviços e Finalização
# ============================================================

create_backend_service() {
    log "Criando serviço systemd do Agent..."

    cat > "/etc/systemd/system/$BACKEND_SERVICE" <<EOF
[Unit]
Description=Proxmox Manager Agent (Local Cloud Test)
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$BACKEND_DIR
EnvironmentFile=$BACKEND_CONFIG_FILE
ExecStart=/usr/local/bin/uv run uvicorn app.main:app --host 0.0.0.0 --port $BACKEND_PORT
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

    systemctl daemon-reload
    systemctl enable "$BACKEND_SERVICE"
    log "Serviço criado."
}

start_backend_service() {
    log "Iniciando Agent..."
    systemctl restart "$BACKEND_SERVICE"
    sleep 3

    if ! systemctl is-active --quiet "$BACKEND_SERVICE"; then
        journalctl -u "$BACKEND_SERVICE" --no-pager -n 50
        error "Agent não iniciou corretamente."
    fi
    log "Agent iniciado com sucesso."
}

check_backend_service() {
    log "Verificando Health Check do Agent..."
    if ! curl -fsS "http://127.0.0.1:$BACKEND_PORT/api/health" >/dev/null; then
        log "Health check via /api/health falhou (ou rota não existe). Tentando porta HTTP pura..."
        if ! curl -fsS "http://127.0.0.1:$BACKEND_PORT" >/dev/null; then
            error "Agent não está respondendo na porta $BACKEND_PORT."
        fi
    fi
    log "Health check OK."
}

main() {
    check_root
    check_os
    prepare_directories
    get_server_ip

    # 1. Banco
    install_database_stack

    # 2. Certificado CA da Cloud Local (se presente)
    configure_local_ca

    # 3. Prepara o Backend (Git Clone) primeiro para que a pasta fique vazia para o Git
    install_uv
    clone_backend

    # 4. Frontend Estático (Agora a pasta do backend já existe e podemos extrair o dist lá dentro)
    install_frontend

    # 5. Configura, instala dependências e sobe o Agent (Backend)
    generate_backend_config
    install_backend_dependencies
    run_database_migrations
    create_backend_service
    start_backend_service
    check_backend_service

    log "========================================="
    log "INSTALAÇÃO LOCAL CONCLUÍDA"
    log "========================================="
    echo
    echo "• Painel Local Proxmox: http://$SERVER_IP:$BACKEND_PORT"
    echo "• Apontando para Cloud: $CLOUD_URL"
    echo "• Arquivo de Config:    $BACKEND_CONFIG_FILE"
    echo
}

main "$@"

