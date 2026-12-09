import csv
import hashlib
import io
import math
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from database.db_manager import DatabaseManager


class ConfiguracoesError(Exception):
    """Erro de regra de negócio no módulo de configurações, permissões e dados."""


class ConfiguracoesService:
    """
    Gerencia usuários, permissões granulares por usuário, backup seguro do SQLite
    e exportação/importação de tabelas em formato CSV (100% offline).
    """

    PERFIS_VALIDOS = {"OPERADOR", "VENDEDOR", "GERENTE", "ADMIN"}

    PERMISSOES_DISPONIVEIS = {
        "PDV_VENDA": "Realizar vendas no PDV",
        "PDV_DESCONTO_EXTRA": "Aplicar desconto acima do padrão/vendedor",
        "CAIXA_SANGRIA": "Registrar sangrias e saídas de caixa",
        "CAIXA_REFORCO": "Registrar reforços de caixa",
        "CAIXA_FECHAMENTO": "Fechar sessões de caixa",
        "PAGAMENTO_ESTORNO": "Estornar/cancelar pagamentos e transações",
        "ESTOQUE_MOVIMENTAR": "Registrar entradas, perdas e ajustes no Kardex",
        "ESTOQUE_DEVOLUCAO": "Processar devolução de mercadorias",
        "CREDIARIO_AJUSTAR_LIMITE": "Alterar limite de crédito de clientes",
        "CREDIARIO_BLOQUEAR": "Bloquear ou desbloquear crediário de clientes",
        "FINANCEIRO_BAIXAR": "Dar baixa em contas a pagar e receber",
        "COMPRAS_GERIR": "Gerenciar fornecedores, compras, recebimentos e lotes",
        "CADASTROS_GERAIS": "Cadastrar/editar produtos, clientes e listas de preço",
        "PDV_VENDAS_CONCILIAR": "Consultar, corrigir, reenviar e encerrar vendas recusadas do PDV",
        "ADMIN_USUARIOS": "Gerenciar usuários e permissões de acesso",
        "ADMIN_BACKUP_DADOS": "Realizar backups SQLite e importar/exportar CSV",
        "RELATORIOS_VER": "Ver o painel gerencial (vendas do dia, estoque crítico) e relatórios",
    }

    TABELAS_EXPORTAVEIS = {
        "produtos",
        "clientes",
        "vendedores",
        "listas_preco",
        "contas_pagar",
        "contas_receber",
        "estoque_kardex",
    }

    def __init__(self, db: DatabaseManager, pasta_backups: str | None = None):
        self.db = db
        base_db = Path(self.db.db_path).resolve().parent
        self.pasta_backups = Path(pasta_backups) if pasta_backups else (base_db / "backups")
        self.pasta_backups.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def gerar_id_externo(prefixo: str = "ID") -> str:
        pref = "".join(ch for ch in (prefixo or "ID").upper() if ch.isalnum())[:6] or "ID"
        return f"{pref}-{uuid.uuid4().hex[:12].upper()}"

    def _resolver_na_pasta_backups(self, caminho: str, rotulo: str) -> Path:
        """Correção auditoria: backup/exportação não podem gravar fora da pasta de backups."""
        base = self.pasta_backups.resolve()
        p = Path(str(caminho))
        alvo = (p if p.is_absolute() else base / p).resolve()
        if alvo != base and base not in alvo.parents:
            raise ConfiguracoesError(f"{rotulo} deve ficar dentro da pasta de backups: {base}")
        return alvo

    @staticmethod
    def _neutralizar_formula_csv(valor: Any) -> Any:
        """Evita injeção de fórmula ao abrir o CSV no Excel/LibreOffice (texto iniciado por = + - @)."""
        if isinstance(valor, str) and valor[:1] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + valor
        return valor

    @staticmethod
    def _limpar_documento(doc: str | None) -> str | None:
        if not doc:
            return None
        limpo = "".join(ch for ch in str(doc).strip() if ch.isdigit())
        return limpo or None

    @staticmethod
    def _parse_float_seguro(valor: Any, padrao: float = 0.0, decimais: int = 2) -> float:
        if valor is None or str(valor).strip() == "":
            return round(padrao, decimais)
        txt = str(valor).strip().replace("R$", "").replace(" ", "")
        if "," in txt and "." in txt:
            txt = txt.replace(".", "").replace(",", ".")
        elif "," in txt:
            txt = txt.replace(",", ".")
        numero = float(txt)
        if not math.isfinite(numero):
            raise ValueError(f"Número inválido: {valor}")
        return round(numero, decimais)

    def _exigir_admin_ou_gerente(
        self,
        conn,
        pin_admin: str | None,
        acao: str,
        registro_id: str,
        detalhes: str = "",
        ator_usuario_id: int | None = None,
        somente_admin: bool = False,
    ) -> int:
        if not pin_admin:
            raise ConfiguracoesError("PIN de administrador/gerente é obrigatório para esta ação.")

        # Correção auditoria: ações de nível ADMIN (criar/promover administrador etc.) exigem PIN de ADMIN.
        perfis_aceitos = "('ADMIN')" if somente_admin else "('ADMIN', 'GERENTE')"
        autorizadores = conn.execute(
            f"""
            SELECT id, pin_gerente_hash, pin_gerente_salt, perfil
            FROM usuarios
            WHERE ativo = 1
              AND UPPER(perfil) IN {perfis_aceitos}
              AND pin_gerente_hash IS NOT NULL
              AND pin_gerente_salt IS NOT NULL
            """
        ).fetchall()

        for auth in autorizadores:
            if self.db.verify_secret(str(pin_admin), auth["pin_gerente_hash"], auth["pin_gerente_salt"]):
                auth_id = int(auth["id"])
                user_id = int(ator_usuario_id) if ator_usuario_id else auth_id
                conn.execute(
                    """
                    INSERT INTO logs_auditoria
                        (usuario_id, autorizador_id, acao, entidade, registro_id, detalhes)
                    VALUES (?, ?, ?, 'configuracoes', ?, ?)
                    """,
                    (user_id, auth_id, acao, str(registro_id), detalhes.strip()),
                )
                return auth_id

        raise ConfiguracoesError("PIN de administrador inválido." if somente_admin else "PIN de administrador/gerente inválido.")

    def _aplicar_permissoes_padrao_perfil(self, conn, usuario_id: int, perfil: str, agora: str) -> None:
        perfil_norm = perfil.upper()
        for perm in self.PERMISSOES_DISPONIVEIS:
            if perfil_norm == "ADMIN":
                permitido = 1
            elif perfil_norm == "GERENTE":
                permitido = 0 if perm == "ADMIN_USUARIOS" else 1
            elif perfil_norm == "VENDEDOR":
                permitido = 1 if perm in {"PDV_VENDA", "CADASTROS_GERAIS"} else 0
            else:
                permitido = 1 if perm in {"PDV_VENDA", "CAIXA_REFORCO", "CAIXA_FECHAMENTO"} else 0

            conn.execute(
                """
                INSERT INTO usuarios_permissoes (usuario_id, permissao, permitido, atualizado_em)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(usuario_id, permissao) DO UPDATE SET
                    permitido = excluded.permitido,
                    atualizado_em = excluded.atualizado_em
                """,
                (usuario_id, perm, permitido, agora),
            )

    def usuario_tem_permissao(self, usuario_id: int, permissao: str) -> bool:
        perm_norm = (permissao or "").strip().upper()
        with self.db.connect() as conn:
            user = conn.execute(
                "SELECT id, perfil, ativo FROM usuarios WHERE id = ?",
                (int(usuario_id),),
            ).fetchone()
            if not user or not bool(user["ativo"]):
                return False
            if str(user["perfil"]).upper() == "ADMIN":
                return True

            row = conn.execute(
                "SELECT permitido FROM usuarios_permissoes WHERE usuario_id = ? AND permissao = ?",
                (int(usuario_id), perm_norm),
            ).fetchone()
            if row is not None:
                return bool(row["permitido"])

            # Sem linha gravada (permissão criada depois do usuário): GERENTE tem tudo, menos gerenciar usuários.
            return str(user["perfil"]).upper() == "GERENTE" and perm_norm != "ADMIN_USUARIOS"

    def criar_usuario_admin(
        self,
        dados: dict[str, Any],
        pin_admin: str | None = None,
        permissoes_customizadas: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        nome = (dados.get("nome") or "").strip()
        login = (dados.get("login") or "").strip().lower()
        senha = dados.get("senha") or ""
        perfil = (dados.get("perfil") or "OPERADOR").strip().upper()
        pin_gerente = dados.get("pin_gerente")

        if not nome or not login or not senha:
            raise ConfiguracoesError("Nome, login e senha são obrigatórios.")
        if perfil not in self.PERFIS_VALIDOS:
            raise ConfiguracoesError(f"Perfil inválido. Use: {sorted(self.PERFIS_VALIDOS)}.")

        senha_hash, salt = self.db.hash_secret(senha)
        pin_hash, pin_salt = (None, None)
        if pin_gerente:
            pin_hash, pin_salt = self.db.hash_secret(str(pin_gerente))

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with self.db.atomic_tx() as conn:
            total_usuarios = conn.execute("SELECT COUNT(*) AS qtd FROM usuarios").fetchone()["qtd"]
            if int(total_usuarios) > 0:
                self._exigir_admin_ou_gerente(
                    conn,
                    pin_admin=pin_admin,
                    acao="CRIAR_USUARIO",
                    registro_id=login,
                    detalhes=f"Novo usuário '{login}' com perfil {perfil}",
                    somente_admin=(perfil == "ADMIN"),
                )
            else:
                # Correção auditoria: sem nenhum usuário, o primeiro precisa ser ADMIN com PIN;
                # senão ninguém poderia autorizar nada depois.
                if perfil != "ADMIN" or not pin_gerente:
                    raise ConfiguracoesError("O primeiro usuário deve ser ADMIN e ter PIN de gerente.")

            dup = conn.execute("SELECT id FROM usuarios WHERE login = ?", (login,)).fetchone()
            if dup:
                raise ConfiguracoesError(f"Login '{login}' já existe.")

            cur = conn.execute(
                """
                INSERT INTO usuarios
                    (nome, login, senha_hash, salt, pin_gerente_hash, pin_gerente_salt, perfil, ativo, criado_em)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (nome, login, senha_hash, salt, pin_hash, pin_salt, perfil, agora),
            )
            novo_id = int(cur.lastrowid)
            self._aplicar_permissoes_padrao_perfil(conn, novo_id, perfil, agora)

            if permissoes_customizadas:
                for perm, flag in permissoes_customizadas.items():
                    perm_norm = perm.strip().upper()
                    if perm_norm not in self.PERMISSOES_DISPONIVEIS:
                        raise ConfiguracoesError(f"Permissão desconhecida: {perm_norm}")
                    conn.execute(
                        """
                        INSERT INTO usuarios_permissoes (usuario_id, permissao, permitido, atualizado_em)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(usuario_id, permissao) DO UPDATE SET
                            permitido = excluded.permitido,
                            atualizado_em = excluded.atualizado_em
                        """,
                        (novo_id, perm_norm, 1 if flag else 0, agora),
                    )

        return self.obter_usuario_com_permissoes(novo_id)

    def definir_permissoes_usuario(
        self,
        usuario_alvo_id: int,
        permissoes: dict[str, bool],
        pin_admin: str,
        novo_perfil: str | None = None,
        ativo: bool | None = None,
    ) -> dict[str, Any]:
        permissoes = permissoes or {}
        if not isinstance(permissoes, dict):
            raise ConfiguracoesError("'permissoes' deve ser um objeto {PERMISSAO: true/false}.")
        if ativo is not None and not isinstance(ativo, bool):
            raise ConfiguracoesError("'ativo' deve ser true ou false.")
        if not permissoes and novo_perfil is None and ativo is None:
            raise ConfiguracoesError("Nenhuma alteração de permissão, perfil ou status foi informada.")

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            alvo = conn.execute(
                "SELECT id, login, perfil, ativo FROM usuarios WHERE id = ?",
                (int(usuario_alvo_id),),
            ).fetchone()
            if not alvo:
                raise ConfiguracoesError(f"Usuário #{usuario_alvo_id} não encontrado.")

            perfil_novo_norm = novo_perfil.strip().upper() if novo_perfil is not None else None
            alvo_e_admin = str(alvo["perfil"]).upper() == "ADMIN"
            mexe_em_admin = (
                alvo_e_admin
                or perfil_novo_norm == "ADMIN"
                or any(str(k).strip().upper().startswith("ADMIN_") for k in permissoes)
            )
            self._exigir_admin_ou_gerente(
                conn,
                pin_admin=pin_admin,
                acao="ATUALIZAR_PERMISSOES_USUARIO",
                registro_id=str(usuario_alvo_id),
                detalhes=f"Usuário '{alvo['login']}' | Permissões: {list(permissoes.keys())}",
                somente_admin=mexe_em_admin,
            )

            # Correção auditoria: nunca deixar o sistema sem um ADMIN ativo.
            if alvo_e_admin and bool(alvo["ativo"]) and (
                (perfil_novo_norm is not None and perfil_novo_norm != "ADMIN") or ativo is False
            ):
                outros = conn.execute(
                    "SELECT COUNT(*) AS qtd FROM usuarios WHERE ativo = 1 AND UPPER(perfil) = 'ADMIN' AND id <> ?",
                    (int(usuario_alvo_id),),
                ).fetchone()["qtd"]
                if int(outros) == 0:
                    raise ConfiguracoesError("Não é possível desativar ou rebaixar o único ADMIN ativo.")

            if novo_perfil is not None:
                perfil_norm = novo_perfil.strip().upper()
                if perfil_norm not in self.PERFIS_VALIDOS:
                    raise ConfiguracoesError(f"Perfil inválido: {perfil_norm}")
                conn.execute(
                    "UPDATE usuarios SET perfil = ? WHERE id = ?",
                    (perfil_norm, int(usuario_alvo_id)),
                )

            if ativo is not None:
                conn.execute(
                    "UPDATE usuarios SET ativo = ? WHERE id = ?",
                    (1 if ativo else 0, int(usuario_alvo_id)),
                )
                if not ativo:
                    conn.execute("DELETE FROM sessoes WHERE usuario_id = ?", (int(usuario_alvo_id),))

            for perm, permitido in permissoes.items():
                perm_norm = perm.strip().upper()
                if perm_norm not in self.PERMISSOES_DISPONIVEIS:
                    raise ConfiguracoesError(f"Permissão inválida: {perm_norm}")
                conn.execute(
                    """
                    INSERT INTO usuarios_permissoes (usuario_id, permissao, permitido, atualizado_em)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(usuario_id, permissao) DO UPDATE SET
                        permitido = excluded.permitido,
                        atualizado_em = excluded.atualizado_em
                    """,
                    (int(usuario_alvo_id), perm_norm, 1 if permitido else 0, agora),
                )

        return self.obter_usuario_com_permissoes(int(usuario_alvo_id))

    def obter_usuario_com_permissoes(self, usuario_id: int) -> dict[str, Any]:
        with self.db.connect() as conn:
            u = conn.execute(
                "SELECT id, nome, login, perfil, ativo, criado_em FROM usuarios WHERE id = ?",
                (int(usuario_id),),
            ).fetchone()
            if not u:
                raise ConfiguracoesError(f"Usuário #{usuario_id} não encontrado.")

            rows = conn.execute(
                "SELECT permissao, permitido FROM usuarios_permissoes WHERE usuario_id = ?",
                (int(usuario_id),),
            ).fetchall()

        perfil_u = str(u["perfil"]).upper()
        # Mesmo padrão de usuario_tem_permissao() para permissões sem linha gravada.
        mapa = {
            perm: perfil_u == "ADMIN" or (perfil_u == "GERENTE" and perm != "ADMIN_USUARIOS")
            for perm in self.PERMISSOES_DISPONIVEIS
        }
        for r in rows:
            if perfil_u != "ADMIN":
                mapa[r["permissao"]] = bool(r["permitido"])

        return {
            "id": int(u["id"]),
            "nome": u["nome"],
            "login": u["login"],
            "perfil": u["perfil"],
            "ativo": bool(u["ativo"]),
            "criado_em": u["criado_em"],
            "permissoes": mapa,
        }

    def gerar_backup_sqlite(self, destino_arquivo: str | None = None) -> dict[str, Any]:
        # Correção auditoria: o nome só tinha resolução de 1 s; dois backups no mesmo segundo se sobrescreviam
        # (inclusive o backup de segurança feito pela restauração, que apagava o arquivo que estava sendo restaurado).
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        caminho_destino = (
            self._resolver_na_pasta_backups(destino_arquivo, "O arquivo de backup")
            if destino_arquivo
            else (self.pasta_backups / f"mercado_backup_{timestamp}.sqlite")
        )
        caminho_destino.parent.mkdir(parents=True, exist_ok=True)

        origem_conn = sqlite3.connect(self.db.db_path, timeout=30.0)
        destino_conn = sqlite3.connect(str(caminho_destino), timeout=30.0)
        try:
            origem_conn.backup(destino_conn)
        finally:
            destino_conn.close()
            origem_conn.close()

        sha256 = hashlib.sha256(caminho_destino.read_bytes()).hexdigest()
        return {
            "backup_id": self.gerar_id_externo("BKP"),
            "arquivo": str(caminho_destino),
            "tamanho_bytes": caminho_destino.stat().st_size,
            "sha256": sha256,
            "criado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def restaurar_backup_sqlite(self, arquivo_backup: str, pin_admin: str) -> dict[str, Any]:
        origem = Path(arquivo_backup)
        # Correção auditoria: o PIN é conferido antes de qualquer leitura do arquivo informado.
        with self.db.atomic_tx() as conn:
            self._exigir_admin_ou_gerente(
                conn,
                pin_admin=pin_admin,
                acao="RESTAURAR_BACKUP_SQLITE",
                registro_id=origem.name,
                detalhes=f"Restauração a partir de {origem}",
                somente_admin=True,
            )

        if not origem.exists() or not origem.is_file():
            raise ConfiguracoesError(f"Arquivo de backup não encontrado: {arquivo_backup}")

        # Correção auditoria: arquivo que não é SQLite gerava DatabaseError (500) e, pior, podia sobrescrever o banco.
        with origem.open("rb") as fh:
            if fh.read(16) != b"SQLite format 3\x00":
                raise ConfiguracoesError("O arquivo informado não é um banco SQLite válido.")

        try:
            check_conn = sqlite3.connect(f"file:{origem.as_posix()}?mode=ro", uri=True)
        except sqlite3.Error as exc:
            raise ConfiguracoesError(f"Não foi possível abrir o backup: {exc}") from exc
        try:
            integridade = check_conn.execute("PRAGMA integrity_check;").fetchone()
            if not integridade or str(integridade[0]).lower() != "ok":
                raise ConfiguracoesError("O arquivo de backup falhou na verificação de integridade SQLite.")
            tabelas = {r[0] for r in check_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            faltando = {"usuarios", "produtos", "clientes", "vendas"} - tabelas
            if faltando:
                raise ConfiguracoesError(f"O arquivo não parece um backup do sistema (faltam tabelas: {sorted(faltando)}).")
        except sqlite3.DatabaseError as exc:
            raise ConfiguracoesError(f"O arquivo de backup está corrompido: {exc}") from exc
        finally:
            check_conn.close()

        pre_backup = self.gerar_backup_sqlite()

        # Correção auditoria: copiar o arquivo por cima do banco em modo WAL pode deixar -wal/-shm antigos
        # e corromper o banco. A API de backup do SQLite restaura de forma segura, sob bloqueio de escrita.
        src = sqlite3.connect(f"file:{origem.as_posix()}?mode=ro", uri=True)
        dst = sqlite3.connect(self.db.db_path, timeout=30.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        # Backup de versão anterior não tem as tabelas de sessão: recria. E nenhuma sessão do backup vale
        # (os tokens de quando o backup foi feito não podem voltar a funcionar).
        self.db.aplicar_schema()
        with self.db.atomic_tx() as conn:
            conn.execute("DELETE FROM sessoes")

        return {
            "status": "RESTAURADO",
            "arquivo_restaurado": str(origem),
            "backup_seguranca_anterior": pre_backup["arquivo"],
            "restaurado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def exportar_tabela_csv(self, tabela: str, caminho_csv: str | None = None, delimitador: str = ";") -> dict[str, Any]:
        tabela_limpa = (tabela or "").strip().lower()
        if tabela_limpa not in self.TABELAS_EXPORTAVEIS:
            raise ConfiguracoesError(
                f"Tabela '{tabela_limpa}' não permitida para exportação. Use: {sorted(self.TABELAS_EXPORTAVEIS)}."
            )

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        destino = (
            self._resolver_na_pasta_backups(caminho_csv, "O arquivo CSV de exportação")
            if caminho_csv
            else (self.pasta_backups / f"export_{tabela_limpa}_{timestamp}.csv")
        )
        destino.parent.mkdir(parents=True, exist_ok=True)

        with self.db.connect() as conn:
            cursor = conn.execute(f"SELECT * FROM {tabela_limpa}")
            colunas = [desc[0] for desc in cursor.description]
            linhas = cursor.fetchall()

        with destino.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f, delimiter=delimitador, quoting=csv.QUOTE_MINIMAL)
            writer.writerow(colunas)
            for r in linhas:
                writer.writerow([self._neutralizar_formula_csv(r[col]) for col in colunas])

        return {
            "export_id": self.gerar_id_externo("EXP"),
            "tabela": tabela_limpa,
            "arquivo_csv": str(destino),
            "total_registros": len(linhas),
            "exportado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def importar_produtos_csv(
        self,
        caminho_csv: str,
        pin_admin: str,
        delimitador: str = ";",
    ) -> dict[str, Any]:
        arquivo = Path(caminho_csv)
        if not arquivo.exists():
            raise ConfiguracoesError(f"Arquivo CSV não encontrado: {caminho_csv}")

        conteudo = arquivo.read_text(encoding="utf-8-sig")
        reader = csv.DictReader(io.StringIO(conteudo), delimiter=delimitador)
        if not reader.fieldnames:
            raise ConfiguracoesError("CSV vazio ou sem cabeçalho.")

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        inseridos = 0
        atualizados = 0

        with self.db.atomic_tx() as conn:
            self._exigir_admin_ou_gerente(
                conn,
                pin_admin=pin_admin,
                acao="IMPORTAR_CSV_PRODUTOS",
                registro_id=arquivo.name,
                detalhes=f"Importação CSV de produtos: {arquivo}",
            )

            for idx, row in enumerate(reader, start=2):
                cod = (row.get("codigo_interno") or "").strip()
                desc = (row.get("descricao") or "").strip()
                if not cod or not desc:
                    raise ConfiguracoesError(f"Linha {idx}: 'codigo_interno' e 'descricao' são obrigatórios.")

                try:
                    preco_venda = self._parse_float_seguro(row.get("preco_venda"), 0.0, 2)
                    preco_custo = self._parse_float_seguro(row.get("preco_custo"), 0.0, 4)
                    estoque_ini = self._parse_float_seguro(row.get("estoque_inicial"), 0.0, 4)
                except ValueError as exc:
                    raise ConfiguracoesError(f"Linha {idx}: valor numérico inválido ({exc}).") from exc
                if preco_venda < 0 or preco_custo < 0 or estoque_ini < 0:
                    raise ConfiguracoesError(f"Linha {idx}: preços e estoque inicial não podem ser negativos.")
                ean = self._limpar_documento(row.get("ean_gtin"))
                unidade = (row.get("unidade") or "UN").strip().upper()
                ncm = (row.get("ncm") or "00000000").strip()
                cfop = (row.get("cfop_padrao") or "5102").strip()

                existente = conn.execute(
                    "SELECT id, estoque_atual FROM produtos WHERE codigo_interno = ?",
                    (cod,),
                ).fetchone()

                try:
                    if existente:
                        conn.execute(
                            """
                            UPDATE produtos
                            SET ean_gtin = COALESCE(?, ean_gtin),
                                descricao = ?,
                                unidade = ?,
                                ncm = ?,
                                cfop_padrao = ?,
                                preco_custo = ?,
                                preco_venda = ?,
                                atualizado_em = ?
                            WHERE id = ?
                            """,
                            (ean, desc, unidade, ncm, cfop, preco_custo, preco_venda, agora, int(existente["id"])),
                        )
                        cur = None
                    else:
                        cur = conn.execute(
                            """
                            INSERT INTO produtos
                                (codigo_interno, ean_gtin, descricao, unidade, ncm, cfop_padrao,
                                 preco_custo, preco_venda, estoque_atual, ativo, atualizado_em)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                            """,
                            (cod, ean, desc, unidade, ncm, cfop, preco_custo, preco_venda, estoque_ini, agora),
                        )
                except sqlite3.IntegrityError as exc:
                    raise ConfiguracoesError(f"Linha {idx}: código ou EAN já usado por outro produto ({exc}).") from exc

                if existente:
                    atualizados += 1
                else:
                    novo_prod_id = int(cur.lastrowid)
                    if estoque_ini > 0:
                        conn.execute(
                            """
                            INSERT INTO estoque_kardex
                                (produto_id, tipo_movimento, quantidade, custo_unitario, saldo_apos,
                                 referencia_tipo, referencia_id, observacao, criado_em)
                            VALUES (?, 'ENTRADA_COMPRA', ?, ?, ?, 'IMPORT_CSV', ?, 'Saldo inicial via CSV', ?)
                            """,
                            (novo_prod_id, estoque_ini, preco_custo, estoque_ini, novo_prod_id, agora),
                        )
                    inseridos += 1

        return {
            "lote_id": self.gerar_id_externo("IMPPRD"),
            "arquivo": str(arquivo),
            "inseridos": inseridos,
            "atualizados": atualizados,
            "importado_em": agora,
        }

    def importar_clientes_csv(
        self,
        caminho_csv: str,
        pin_admin: str,
        delimitador: str = ";",
    ) -> dict[str, Any]:
        arquivo = Path(caminho_csv)
        if not arquivo.exists():
            raise ConfiguracoesError(f"Arquivo CSV não encontrado: {caminho_csv}")

        conteudo = arquivo.read_text(encoding="utf-8-sig")
        reader = csv.DictReader(io.StringIO(conteudo), delimiter=delimitador)
        if not reader.fieldnames:
            raise ConfiguracoesError("CSV de clientes vazio ou sem cabeçalho.")

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        inseridos = 0
        atualizados = 0

        with self.db.atomic_tx() as conn:
            self._exigir_admin_ou_gerente(
                conn,
                pin_admin=pin_admin,
                acao="IMPORTAR_CSV_CLIENTES",
                registro_id=arquivo.name,
                detalhes=f"Importação CSV de clientes: {arquivo}",
            )

            for idx, row in enumerate(reader, start=2):
                nome = (row.get("nome") or "").strip()
                if not nome:
                    raise ConfiguracoesError(f"Linha {idx}: 'nome' é obrigatório.")

                cpf_cnpj = self._limpar_documento(row.get("cpf_cnpj"))
                telefone = (row.get("telefone") or "").strip() or None
                email = (row.get("email") or "").strip() or None
                endereco = (row.get("endereco") or "").strip() or None
                data_nasc = (row.get("data_nascimento") or "").strip() or None
                obs_crm = (row.get("observacoes_crm") or "").strip() or None

                try:
                    limite_credito = max(0.0, self._parse_float_seguro(row.get("limite_credito"), 0.0, 2))
                except ValueError as exc:
                    raise ConfiguracoesError(f"Linha {idx}: 'limite_credito' inválido.") from exc

                flag_bloq_raw = str(row.get("bloqueado_crediario") or "0").strip().lower()
                bloqueado = 1 if flag_bloq_raw in ("1", "true", "sim", "s", "yes", "bloqueado") else 0

                existente = None
                if cpf_cnpj:
                    existente = conn.execute(
                        "SELECT id FROM clientes WHERE cpf_cnpj = ?",
                        (cpf_cnpj,),
                    ).fetchone()

                if existente:
                    conn.execute(
                        """
                        UPDATE clientes
                        SET nome = ?,
                            telefone = COALESCE(?, telefone),
                            email = COALESCE(?, email),
                            endereco = COALESCE(?, endereco),
                            limite_credito = ?,
                            bloqueado_crediario = ?,
                            data_nascimento = COALESCE(?, data_nascimento),
                            observacoes_crm = COALESCE(?, observacoes_crm)
                        WHERE id = ?
                        """,
                        (
                            nome,
                            telefone,
                            email,
                            endereco,
                            limite_credito,
                            bloqueado,
                            data_nasc,
                            obs_crm,
                            int(existente["id"]),
                        ),
                    )
                    atualizados += 1
                else:
                    conn.execute(
                        """
                        INSERT INTO clientes
                            (nome, cpf_cnpj, telefone, email, endereco,
                             limite_credito, saldo_devedor, bloqueado_crediario,
                             data_nascimento, observacoes_crm, criado_em)
                        VALUES (?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?)
                        """,
                        (
                            nome,
                            cpf_cnpj,
                            telefone,
                            email,
                            endereco,
                            limite_credito,
                            bloqueado,
                            data_nasc,
                            obs_crm,
                            agora,
                        ),
                    )
                    inseridos += 1

        return {
            "lote_id": self.gerar_id_externo("IMPCLI"),
            "arquivo": str(arquivo),
            "inseridos": inseridos,
            "atualizados": atualizados,
            "importado_em": agora,
        }
