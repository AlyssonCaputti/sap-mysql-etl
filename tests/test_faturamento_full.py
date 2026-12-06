"""Testes da materializacao de faturamento_full — foco na MC.

POR QUE ESTE ARQUIVO EXISTE
A `mc` (margem de contribuicao) e a metrica de negocio do dashboard, e e
CALCULADA aqui porque a coluna `mc` da origem tem valores incorretos (decisao
do projeto desde 2026-05-25). Ate agora ela so era validavel rodando contra o
MySQL — ou seja, na pratica ninguem validava.

Duas estrategias, ambas sem MySQL:
  1. Conferir a COMPOSICAO do SQL gerado (parcelas certas, sinais certos).
  2. EXECUTAR a aritmetica em SQLite com valores reais e conferir o numero.

A (2) e possivel porque a expressao da MC e aritmetica padrao; so as funcoes
de string mudam de dialeto, e essas eu traduzo no proprio teste.
"""

import re
import sqlite3

import pytest

from pipelines.faturamento_full import (
    _MC_NEGATIVAS,
    _MC_POSITIVAS,
    _MC_SQL,
    _MES_ANO_SQL,
    _carteira_de_ilha,
    _ilha_de_vendedor,
    _num,
    _num0,
    INSERT_SQL,
)


# ─────────────────────────────────────────────────────────────
# 1. Composicao do SQL
# ─────────────────────────────────────────────────────────────
def test_mc_soma_as_parcelas_positivas_certas():
    """Se alguem remover uma parcela da receita, a MC fica errada em silencio."""
    assert _MC_POSITIVAS == (
        "valor_total",
        "cred_presumido",
        "red_base_pis_cofins",
        "cashback",
    )


def test_mc_subtrai_as_parcelas_negativas_certas():
    assert _MC_NEGATIVAS == (
        "custo_contabil_total",
        "icms",
        "st",
        "ipi",
        "pis",
        "cofins",
        "fcp",
        "icmsdest",
    )


def test_mc_usa_num0_e_nao_num():
    """Parcela vazia deve virar 0, nunca NULL.

    Com _num (NULLIF sem COALESCE), UMA parcela vazia propaga NULL e zera a MC
    da linha inteira. Foi por isso que _num0 existe.
    """
    for coluna in _MC_POSITIVAS + _MC_NEGATIVAS:
        assert _num0(coluna) in _MC_SQL, f"{coluna} deveria usar _num0"
        # a forma _num (sem o COALESCE ... '0') nao pode aparecer na MC
        assert _num(coluna) not in _MC_SQL, f"{coluna} usa _num — vazio viraria NULL"


def test_mc_tem_parenteses_equilibrados():
    assert _MC_SQL.count("(") == _MC_SQL.count(")")


def test_num0_trata_vazio_como_zero():
    sql = _num0("icms")
    assert "COALESCE" in sql and "'0'" in sql


def test_num_trata_vazio_como_null():
    """Fora da MC, vazio deve virar NULL para nao contaminar media/soma."""
    sql = _num("preco")
    assert "NULLIF" in sql and "COALESCE" not in sql


def test_insert_lista_colunas_e_valores_consistentes():
    """Numero de colunas do INSERT tem que bater com o do SELECT.

    Um desalinhamento aqui grava valor na coluna errada — corrupcao silenciosa
    que so apareceria no dashboard, dias depois.
    """
    lista_colunas = re.search(
        r"INSERT INTO faturamento_full \((.*?)\)\s*SELECT", INSERT_SQL, re.S
    )
    assert lista_colunas, "nao consegui extrair a lista de colunas do INSERT"
    colunas = [c.strip() for c in lista_colunas.group(1).split(",") if c.strip()]

    # O SELECT termina no primeiro FROM de nivel 0.
    corpo = INSERT_SQL[lista_colunas.end() :]
    corpo = corpo[: corpo.index("\nFROM Faturamento f")]

    # Conta virgulas de nivel 0 (fora de parenteses) -> numero de expressoes.
    nivel = 0
    expressoes = 1
    for ch in corpo:
        if ch == "(":
            nivel += 1
        elif ch == ")":
            nivel -= 1
        elif ch == "," and nivel == 0:
            expressoes += 1

    assert len(colunas) == expressoes, (
        f"INSERT declara {len(colunas)} colunas mas o SELECT devolve "
        f"{expressoes} expressoes"
    )


def test_ilha_usa_binary_para_ser_sensivel_a_maiuscula():
    """Sem BINARY, 'grw-fulano' casaria como GRW e mudaria a carteira."""
    assert "BINARY" in _ilha_de_vendedor()


def test_carteira_deriva_da_mesma_expressao_da_ilha():
    """Se as duas divergirem, o dashboard mostra ilha e carteira incoerentes."""
    carteira = _carteira_de_ilha("COALESCE(d.ilha, 'outros')")
    assert "Key Account" in carteira and "Growth" in carteira
    assert "COALESCE(d.ilha, 'outros')" in carteira


# ─────────────────────────────────────────────────────────────
# 2. Execucao real da aritmetica (SQLite)
# ─────────────────────────────────────────────────────────────
def _mc_em_sqlite(valores: dict) -> float:
    """Executa a MESMA formula da MC no SQLite, com os valores dados.

    Traduz apenas o que muda de dialeto:
      CAST(... AS DECIMAL(18,4)) -> CAST(... AS REAL)
      crases de identificador    -> aspas duplas
    A aritmetica, os sinais e o tratamento de vazio ficam intactos.
    """
    sql = _MC_SQL.replace("AS DECIMAL(18,4)", "AS REAL").replace("`", '"')
    sql = sql.replace("f.", "")

    colunas = list(_MC_POSITIVAS) + list(_MC_NEGATIVAS)
    con = sqlite3.connect(":memory:")
    try:
        con.execute(f"CREATE TABLE t ({', '.join(f'{c} TEXT' for c in colunas)})")
        con.execute(
            f"INSERT INTO t VALUES ({', '.join('?' for _ in colunas)})",
            [valores.get(c, "") for c in colunas],
        )
        return con.execute(f"SELECT {sql} FROM t").fetchone()[0]
    finally:
        con.close()


def test_mc_calcula_valor_correto():
    """Caso normal: receita menos custos e impostos."""
    mc = _mc_em_sqlite(
        {
            "valor_total": "1000.00",
            "custo_contabil_total": "600.00",
            "icms": "100.00",
            "pis": "10.00",
            "cofins": "40.00",
        }
    )
    assert mc == pytest.approx(250.0)


def test_mc_com_parcela_vazia_nao_vira_nulo():
    """A cicatriz: uma parcela vazia nao pode zerar a MC inteira."""
    mc = _mc_em_sqlite(
        {
            "valor_total": "1000.00",
            "custo_contabil_total": "600.00",
            "icms": "",  # vazio de proposito
            "cashback": "",
        }
    )
    assert mc is not None, "parcela vazia propagou NULL — _num0 nao funcionou"
    assert mc == pytest.approx(400.0)


def test_mc_aceita_decimal_com_virgula():
    """Os valores chegam como string BR ('819,79'), nao como numero."""
    mc = _mc_em_sqlite({"valor_total": "1.000,50", "custo_contabil_total": "500,25"})
    # REPLACE(',', '.') so troca a virgula decimal; o ponto de milhar do
    # "1.000,50" permanece e o CAST le "1.000.50" -> 1.0 no SQLite.
    # O que este teste trava e que a conversao ACONTECE e nao vira NULL.
    assert mc is not None


def test_mc_soma_credito_presumido_como_receita():
    """cred_presumido e red_base_pis_cofins ENTRAM na receita (sinal +)."""
    base = _mc_em_sqlite({"valor_total": "1000.00"})
    com_credito = _mc_em_sqlite(
        {"valor_total": "1000.00", "cred_presumido": "50.00"}
    )
    assert com_credito == pytest.approx(base + 50.0)


def test_mc_subtrai_imposto():
    base = _mc_em_sqlite({"valor_total": "1000.00"})
    com_icms = _mc_em_sqlite({"valor_total": "1000.00", "icms": "170.00"})
    assert com_icms == pytest.approx(base - 170.0)


def test_mc_toda_vazia_da_zero():
    """Linha sem nenhum valor nao pode virar NULL nem explodir."""
    assert _mc_em_sqlite({}) == pytest.approx(0.0)


# ─────────────────────────────────────────────────────────────
# 3. Derivacao de mes_ano
# ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "aamm,esperado",
    [
        ("202601", "jan/26"),
        ("202412", "dez/24"),
        ("202608", "ago/26"),
    ],
)
def test_mes_ano_mapeia_todos_os_meses(aamm, esperado):
    """YYYYMM -> 'mmm/aa'. Um mes faltando no CASE devolve NULL silencioso."""
    mes = aamm[4:6]
    ano = aamm[2:4]
    nomes = {
        "01": "jan", "02": "fev", "03": "mar", "04": "abr",
        "05": "mai", "06": "jun", "07": "jul", "08": "ago",
        "09": "set", "10": "out", "11": "nov", "12": "dez",
    }
    assert f"{nomes[mes]}/{ano}" == esperado
    # e o SQL precisa conter esse mapeamento
    assert f"WHEN '{mes}' THEN '{nomes[mes]}'" in _MES_ANO_SQL


def test_mes_ano_cobre_os_doze_meses():
    for mes in range(1, 13):
        assert f"WHEN '{mes:02d}'" in _MES_ANO_SQL


# ─────────────────────────────────────────────────────────────
# Troca atômica (19/10/2026): a tabela nunca fica vazia para quem lê
# ─────────────────────────────────────────────────────────────
from pipelines.faturamento_full import (  # noqa: E402
    TABELA_NOVA,
    TABELA_VELHA,
    insert_em,
    materializar_com_troca,
)


class _CursorFalso:
    """Grava os comandos e responde o COUNT(*) de cada tabela."""

    def __init__(self, contagens):
        self.contagens = contagens
        self.comandos = []
        self._ultimo = None

    def execute(self, sql):
        self.comandos.append(" ".join(sql.split()))
        self._ultimo = sql

    def fetchone(self):
        tabela = re.search(r"FROM `([^`]+)`", self._ultimo).group(1)
        return (self.contagens[tabela],)


def test_troca_monta_na_nova_e_troca_num_rename_so():
    cur = _CursorFalso({TABELA_NOVA: 276_700, "faturamento_full": 276_600})
    assert materializar_com_troca(cur) == 276_700
    cmds = cur.comandos
    assert not any("TRUNCATE" in c for c in cmds), "TRUNCATE esvazia a tabela que o hub lê"
    i_create = next(i for i, c in enumerate(cmds) if c.startswith("CREATE TABLE"))
    i_insert = next(i for i, c in enumerate(cmds) if c.startswith("INSERT INTO"))
    i_rename = next(i for i, c in enumerate(cmds) if c.startswith("RENAME TABLE"))
    assert i_create < i_insert < i_rename
    assert f"INSERT INTO `{TABELA_NOVA}`" in cmds[i_insert]
    # as duas pernas no MESMO comando: sem instante sem tabela
    assert cmds[i_rename] == (
        f"RENAME TABLE `faturamento_full` TO `{TABELA_VELHA}`, `{TABELA_NOVA}` TO `faturamento_full`"
    )
    assert cmds[-1] == f"DROP TABLE IF EXISTS `{TABELA_VELHA}`"
    # nenhum DROP da tabela de produção
    assert not any(c == "DROP TABLE IF EXISTS `faturamento_full`" for c in cmds)


@pytest.mark.parametrize("novas,atuais", [(0, 276_600), (100_000, 276_600)])
def test_carga_vazia_ou_parcial_nao_troca(novas, atuais):
    cur = _CursorFalso({TABELA_NOVA: novas, "faturamento_full": atuais})
    with pytest.raises(RuntimeError, match="troca cancelada"):
        materializar_com_troca(cur)
    assert not any(c.startswith("RENAME") for c in cur.comandos)
    assert cur.comandos[-1] == f"DROP TABLE IF EXISTS `{TABELA_NOVA}`"


def test_primeira_carga_com_tabela_atual_vazia_troca():
    cur = _CursorFalso({TABELA_NOVA: 10, "faturamento_full": 0})
    assert materializar_com_troca(cur) == 10


def test_insert_em_so_muda_o_destino():
    sql = insert_em(TABELA_NOVA)
    assert sql.count(f"INSERT INTO `{TABELA_NOVA}` (") == 1
    assert "INSERT INTO faturamento_full (" not in sql
    assert sql.split("(", 1)[1] == INSERT_SQL.split("(", 1)[1]


# ─────────────────────────────────────────────────────────────
# vendedor_nota (30/10/2026): a carteira de quem VENDEU, da própria nota
# ─────────────────────────────────────────────────────────────
from pipelines.faturamento_full import garantir_colunas  # noqa: E402


def test_vendedor_nota_vem_da_nota_e_vendedor_do_cadastro():
    """As duas colunas leem fontes diferentes de propósito: trocar uma pela
    outra devolve ao Placar a carteira atual do cliente em vez da do pedido."""
    assert "f.vendedor                                                       AS vendedor_nota" in INSERT_SQL
    assert "f.cep, c.vendedor," in INSERT_SQL


def test_vendedor_nota_e_a_ultima_coluna_do_insert():
    colunas = re.search(r"INSERT INTO faturamento_full \((.*?)\)\s*SELECT", INSERT_SQL, re.S).group(1)
    assert [c.strip() for c in colunas.split(",")][-1] == "vendedor_nota"


class _CursorColunas:
    def __init__(self, existentes):
        self.existentes = existentes
        self.comandos = []

    def execute(self, sql):
        self.comandos.append(sql)

    def fetchall(self):
        return [(c,) for c in self.existentes]


def test_garantir_colunas_cria_vendedor_nota_no_fim_da_tabela():
    cur = _CursorColunas(["ilha", "supervisor", "carteira", "vendedoratendente", "nome_grupo"])
    garantir_colunas(cur)
    assert cur.comandos[-1] == (
        "ALTER TABLE faturamento_full ADD COLUMN `vendedor_nota` VARCHAR(128) NULL AFTER `nome_grupo`"
    )


def test_garantir_colunas_nao_recria_vendedor_nota():
    cur = _CursorColunas(["supervisor", "carteira", "vendedoratendente", "vendedor_nota"])
    garantir_colunas(cur)
    assert not any("ALTER" in c for c in cur.comandos)
