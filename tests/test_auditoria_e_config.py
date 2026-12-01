import csv
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from database.db_manager import DatabaseManager
from core.auditoria_correcoes import AuditoriaErro, ServicoAuditoriaCorrecoes
from modules.configuracoes.service import ConfiguracoesError, ConfiguracoesService


class TestAuditoriaEConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(__file__).resolve().parent.parent
        self.schema_path = str(root / "database" / "schema.sql")
        self.db_path = str(Path(self.tmp.name) / "mercado_test.db")
        self.db = DatabaseManager(db_path=self.db_path, schema_path=self.schema_path)
        self.cfg = ConfiguracoesService(self.db, pasta_backups=str(Path(self.tmp.name) / "backups"))
        self.aud = ServicoAuditoriaCorrecoes(self.db)

        self.admin = self.cfg.criar_usuario_admin({
            "nome": "Administrador",
            "login": "admin",
            "senha": "123",
            "perfil": "ADMIN",
            "pin_gerente": "9999",
        })
        self.op = self.cfg.criar_usuario_admin(
            {"nome": "Operador Caixa", "login": "caixa1", "senha": "123", "perfil": "OPERADOR"},
            pin_admin="9999",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_permissoes_backup_e_csv_clientes_produtos(self):
        self.assertFalse(self.cfg.usuario_tem_permissao(self.op["id"], "CAIXA_SANGRIA"))
        atualizado = self.cfg.definir_permissoes_usuario(
            usuario_alvo_id=self.op["id"],
            permissoes={"CAIXA_SANGRIA": True},
            pin_admin="9999",
        )
        self.assertTrue(atualizado["permissoes"]["CAIXA_SANGRIA"])

        csv_cli = Path(self.tmp.name) / "clientes.csv"
        with csv_cli.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["nome", "cpf_cnpj", "telefone", "limite_credito"])
            w.writerow(["Maria Silva", "123.456.789-01", "79999990000", "350,00"])

        res_cli = self.cfg.importar_clientes_csv(str(csv_cli), pin_admin="9999", delimitador=";")
        self.assertEqual(res_cli["inseridos"], 1)
        self.assertTrue(res_cli["lote_id"].startswith("IMPCLI-"))

        exp_cli = self.cfg.exportar_tabela_csv("clientes", delimitador=";")
        self.assertEqual(exp_cli["total_registros"], 1)
        self.assertTrue(Path(exp_cli["arquivo_csv"]).exists())

        bkp = self.cfg.gerar_backup_sqlite()
        self.assertTrue(Path(bkp["arquivo"]).exists())
        self.assertTrue(bkp["backup_id"].startswith("BKP-"))

    def test_devolucao_e_estorno(self):
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            conn.execute(
                """
                INSERT INTO clientes (nome, limite_credito, saldo_devedor, criado_em)
                VALUES ('Cliente Teste', 500.0, 100.0, ?)
                """,
                (agora,),
            )
            conn.execute(
                """
                INSERT INTO produtos (codigo_interno, descricao, unidade, preco_custo, preco_venda, estoque_atual, atualizado_em)
                VALUES ('P01', 'Feijao 1kg', 'KG', 5.0, 8.0, 20.0, ?)
                """,
                (agora,),
            )
            conn.execute(
                """
                INSERT INTO contas_receber (cliente_id, numero_parcela, total_parcelas, valor_original, valor_recebido, data_vencimento, status, criado_em)
                VALUES (1, 1, 1, 100.0, 0.0, '2026-12-20', 'ABERTA', ?)
                """,
                (agora,),
            )

        res = self.aud.processar_devolucao_completa(
            usuario_id=self.op["id"],
            itens=[{"produto_id": 1, "quantidade": 5.0, "preco_unitario": 8.0}],
            forma_ressarcimento="ABATER_CREDIARIO",
            motivo="Troca de lote",
            pin_gerente="9999",
            cliente_id=1,
        )
        self.assertEqual(res["status"], "CONCLUIDA")
        self.assertAlmostEqual(res["abatido_crediario"], 40.0, places=2)

        with self.assertRaises(AuditoriaErro):
            self.aud.processar_devolucao_completa(
                usuario_id=self.op["id"],
                itens=[{"produto_id": 1, "quantidade": 1.0}],
                forma_ressarcimento="ABATER_CREDIARIO",
                motivo="PIN inválido",
                pin_gerente="0000",
                cliente_id=1,
            )


if __name__ == "__main__":
    unittest.main()
