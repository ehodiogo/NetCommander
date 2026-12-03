import io
import os
import sqlite3
import subprocess
import tempfile
from datetime import datetime
from unittest import mock
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from core.estatisticas import estatisticas_execucoes
from core.forms import MaquinaForm, TerminalForm
from core.executor import (
    _comando_a_executar,
    _execucao_cancelada,
    garantir_maquina_ligada,
    worker,
)
from core.utils import maquina_esta_online, ping_responde, porta_ssh_responde
from execucoes.models import Execucao, Comando, ResultadoMaquina
from salas.models import Sala
from maquinas.models import Maquina

User = get_user_model()


def _resultado_ping(returncode=0, stdout=''):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr='')


class PingFlagsTests(TestCase):
    def test_windows_usa_n_1_e_w_em_milissegundos(self):
        with mock.patch('core.utils.platform.system', return_value='Windows'), \
             mock.patch('core.utils.subprocess.run',
                        return_value=_resultado_ping(stdout='TTL=128')) as mock_run:
            online, ttl = ping_responde('10.0.0.9')

        self.assertTrue(online)
        self.assertEqual(ttl, 128)
        self.assertEqual(
            mock_run.call_args[0][0],
            ['ping', '-n', '1', '-w', '1000', '10.0.0.9'],
        )

    def test_linux_mantem_c_1_e_w_em_segundos(self):
        with mock.patch('core.utils.platform.system', return_value='Linux'), \
             mock.patch('core.utils.subprocess.run',
                        return_value=_resultado_ping(stdout='ttl=64')) as mock_run:
            online, ttl = ping_responde('10.0.0.9')

        self.assertTrue(online)
        self.assertEqual(ttl, 64)
        self.assertEqual(
            mock_run.call_args[0][0],
            ['ping', '-c', '1', '-W', '1', '10.0.0.9'],
        )

    def test_ping_sem_resposta_retorna_offline(self):
        with mock.patch('core.utils.platform.system', return_value='Windows'), \
             mock.patch('core.utils.subprocess.run',
                        return_value=_resultado_ping(returncode=1)):
            self.assertEqual(ping_responde('10.0.0.9'), (False, None))

    def test_timeout_no_ping_retorna_offline(self):
        with mock.patch('core.utils.platform.system', return_value='Linux'), \
             mock.patch('core.utils.subprocess.run',
                        side_effect=subprocess.TimeoutExpired('ping', 5)):
            self.assertEqual(ping_responde('10.0.0.9'), (False, None))


class PortaSshTests(TestCase):
    def test_porta_aberta(self):
        with mock.patch('core.utils.socket.create_connection') as mock_conn:
            self.assertTrue(porta_ssh_responde('10.0.0.9', 2222))
        mock_conn.assert_called_once()
        self.assertEqual(mock_conn.call_args[0][0], ('10.0.0.9', 2222))

    def test_porta_fechada(self):
        with mock.patch('core.utils.socket.create_connection',
                        side_effect=OSError('recusada')):
            self.assertFalse(porta_ssh_responde('10.0.0.9'))

    def test_porta_padrao_quando_vazia(self):
        with mock.patch('core.utils.socket.create_connection') as mock_conn:
            porta_ssh_responde('10.0.0.9', None)
        self.assertEqual(mock_conn.call_args[0][0][1], 22)


class MaquinaEstaOnlineTests(TestCase):
    def test_online_quando_ping_responde(self):
        with mock.patch('core.utils.ping_responde', return_value=(True, 128)) as mock_ping, \
             mock.patch('core.utils.porta_ssh_responde') as mock_porta:
            self.assertEqual(maquina_esta_online('10.0.0.9'), (True, 128))
        mock_porta.assert_not_called()
        mock_ping.assert_called_once()

    def test_windows_usa_fallback_tcp_quando_ping_falha(self):
        with mock.patch('core.utils.platform.system', return_value='Windows'), \
             mock.patch('core.utils.subprocess.run',
                        return_value=_resultado_ping(returncode=1)), \
             mock.patch('core.utils.socket.create_connection') as mock_conn:
            online, ttl = maquina_esta_online('10.0.0.9', 2222)

        self.assertTrue(online)
        self.assertIsNone(ttl)
        self.assertEqual(mock_conn.call_args[0][0], ('10.0.0.9', 2222))

    def test_servidor_linux_usa_fallback_tcp_quando_ping_falha(self):
        with mock.patch('core.utils.platform.system', return_value='Linux'), \
             mock.patch('core.utils.subprocess.run',
                        return_value=_resultado_ping(returncode=1)), \
             mock.patch('core.utils.socket.create_connection') as mock_conn:
            self.assertEqual(maquina_esta_online('10.0.0.9', 2222), (True, None))
        self.assertEqual(mock_conn.call_args[0][0], ('10.0.0.9', 2222))

    def test_servidor_linux_offline_quando_ping_e_porta_falham(self):
        with mock.patch('core.utils.platform.system', return_value='Linux'), \
             mock.patch('core.utils.subprocess.run',
                        return_value=_resultado_ping(returncode=1)), \
             mock.patch('core.utils.socket.create_connection',
                        side_effect=OSError('recusada')):
            self.assertEqual(maquina_esta_online('10.0.0.9'), (False, None))

    def test_windows_offline_quando_ping_e_porta_falham(self):
        with mock.patch('core.utils.platform.system', return_value='Windows'), \
             mock.patch('core.utils.subprocess.run',
                        return_value=_resultado_ping(returncode=1)), \
             mock.patch('core.utils.socket.create_connection',
                        side_effect=OSError('recusada')):
            self.assertEqual(maquina_esta_online('10.0.0.9'), (False, None))


class PortaSshMaquinaTests(TestCase):
    def test_porta_padrao_no_cadastro(self):
        maquina = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55', tipo_os='windows'
        )
        self.assertEqual(maquina.porta_ssh, 22)

    def test_form_aceita_porta_customizada(self):
        form = MaquinaForm(data={
            'nome': 'PC1',
            'mac_address': '00:11:22:33:44:55',
            'tipo_os': 'windows',
            'porta_ssh': 2222,
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['porta_ssh'], 2222)

    def test_form_recusa_porta_invalida(self):
        form = MaquinaForm(data={
            'nome': 'PC1',
            'mac_address': '00:11:22:33:44:55',
            'tipo_os': 'windows',
            'porta_ssh': 70000,
        })
        self.assertFalse(form.is_valid())
        self.assertIn('porta_ssh', form.errors)


class TerminalFormTests(TestCase):
    def test_form_valido(self):
        form = TerminalForm(data={'os_alvo': 'debian', 'comando_texto': 'ls -la'})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data['comando_texto'], 'ls -la')

    def test_form_remove_espacos(self):
        form = TerminalForm(data={'os_alvo': 'windows', 'comando_texto': '  whoami  '})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data['comando_texto'], 'whoami')

    def test_form_comando_em_branco(self):
        form = TerminalForm(data={'os_alvo': 'windows', 'comando_texto': '   '})
        self.assertFalse(form.is_valid())
        self.assertIn('comando_texto', form.errors)

    def test_form_sem_comando(self):
        form = TerminalForm(data={'os_alvo': 'debian'})
        self.assertFalse(form.is_valid())


class ComandoAExecutarTests(TestCase):
    def test_usa_comando_texto_quando_informado(self):
        self.assertEqual(_comando_a_executar(None, 'debian', 'whoami'), 'whoami')

    def test_usa_comando_linux_do_model(self):
        comando = Comando(nome='x', comando_linux='ls', comando_windows='dir')
        self.assertEqual(_comando_a_executar(comando, 'debian'), 'ls')

    def test_usa_comando_windows_do_model(self):
        comando = Comando(nome='x', comando_linux='ls', comando_windows='dir')
        self.assertEqual(_comando_a_executar(comando, 'windows'), 'dir')

    def test_retorna_vazio_sem_comando(self):
        self.assertEqual(_comando_a_executar(None, 'debian'), '')


class ExecucaoStrTests(TestCase):
    def test_str_com_comando_nulo_usa_comando_texto(self):
        execucao = Execucao(comando=None, comando_texto='hostname')
        self.assertIn('hostname', str(execucao))

    def test_str_sem_comando_nem_texto(self):
        execucao = Execucao(comando=None, comando_texto=None)
        self.assertIn('Terminal', str(execucao))


class TerminalExecutarTests(TestCase):
    def setUp(self):
        self.client = Client()
        user = User.objects.create_user(username='admin', password='x')
        self.client.force_login(user)

        self.sala = Sala.objects.create(nome='Lab 1')
        self.maquina = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55', tipo_os='debian'
        )
        self.sala.maquinas.add(self.maquina)

    def _post(self, **extra):
        data = {
            'os_alvo': 'debian',
            'comando_texto': 'hostname',
            'modo': 'sala',
            'sala': self.sala.id,
        }
        data.update(extra)
        return self.client.post(reverse('terminal_executar'), data)

    def test_cria_execucao_por_sala(self):
        with mock.patch('core.views.execucao._rodar_execucao_sala'):
            resp = self._post()
        self.assertEqual(resp.status_code, 202)
        execucao = Execucao.objects.get(id=resp.json()['dados']['execucao_id'])
        self.assertIsNone(execucao.comando)
        self.assertEqual(execucao.comando_texto, 'hostname')
        self.assertEqual(execucao.os_alvo, 'debian')
        self.assertEqual(execucao.sala, self.sala)
        self.assertEqual(execucao.total_maquinas, 1)

    def test_cria_execucao_por_maquina_avulsa(self):
        with mock.patch('core.views.execucao._rodar_execucao_maquina'):
            resp = self._post(
                modo='maquina', maquina=self.maquina.id,
                os_alvo='windows', comando_texto='whoami'
            )
        self.assertEqual(resp.status_code, 202)
        execucao = Execucao.objects.get(id=resp.json()['dados']['execucao_id'])
        self.assertIsNone(execucao.sala)
        self.assertIsNone(execucao.comando)
        self.assertEqual(execucao.os_alvo, 'windows')
        self.assertEqual(execucao.comando_texto, 'whoami')
        self.assertEqual(execucao.total_maquinas, 1)

    def test_requisicao_invalida_retorna_400(self):
        resp = self._post(comando_texto='   ')
        self.assertEqual(resp.status_code, 400)

    def test_sem_sala_retorna_400(self):
        resp = self._post(sala='')
        self.assertEqual(resp.status_code, 400)

    def test_bloqueia_execucao_duplicada_na_sala(self):
        Execucao.objects.create(
            comando=None, sala=self.sala, status='em_andamento',
            total_maquinas=1, comando_texto='anterior', os_alvo='debian'
        )
        with mock.patch('core.views.execucao._rodar_execucao_sala'):
            resp = self._post()
        self.assertEqual(resp.status_code, 409)

    def test_pagina_terminal_200(self):
        resp = self.client.get(reverse('terminal'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Terminal')

    def test_status_retorna_envelope(self):
        execucao = Execucao.objects.create(
            comando=None, sala=self.sala, status='em_andamento',
            total_maquinas=1, comando_texto='hostname', os_alvo='debian'
        )
        resp = self.client.get(reverse('execucao_status', args=[execucao.id]))
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['dados']['status'], 'em_andamento')

    def test_terminal_retorna_dados_salas_json(self):
        resp = self.client.get(reverse('terminal'))
        self.assertContains(resp, 'id="dados-salas"')

    def test_terminal_executar_retorna_envelope(self):
        with mock.patch('core.views.execucao._rodar_execucao_sala'):
            resp = self._post()
        payload = resp.json()
        self.assertTrue(payload['ok'])
        self.assertIn('execucao_id', payload['dados'])


class PaginasRenderTests(TestCase):
    def setUp(self):
        self.client = Client()
        user = User.objects.create_user(username='admin', password='x')
        self.client.force_login(user)
        self.sala = Sala.objects.create(nome='Lab 1')
        self.maquina = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55', tipo_os='debian'
        )
        self.sala.maquinas.add(self.maquina)
        self.comando = Comando.objects.create(
            nome='Atualizar', comando_linux='apt update', comando_windows=''
        )

    def test_dashboard_200(self):
        resp = self.client.get(reverse('home'))
        self.assertEqual(resp.status_code, 200)

    def test_dashboard_landing_mostra_resumo(self):
        resp = self.client.get(reverse('home'))
        self.assertContains(resp, 'Salas')
        self.assertContains(resp, 'Máquinas')
        self.assertContains(resp, 'Scripts')
        self.assertContains(resp, 'Execuções')

    def test_dashboard_landing_mostra_desempenho_antes_do_historico_aberto(self):
        resp = self.client.get(reverse('home'))
        self.assertContains(resp, 'class="collapse show" id="historicoCollapse"')
        self.assertLess(
            resp.content.index(b'id="titulo-desempenho"'),
            resp.content.index(b'id="historicoCollapse"'),
        )

    def test_execucao_200(self):
        resp = self.client.get(reverse('execucao'))
        self.assertEqual(resp.status_code, 200)

    def test_execucao_inclui_dados_json(self):
        resp = self.client.get(reverse('execucao'))
        self.assertContains(resp, 'id="dados-salas"')
        self.assertContains(resp, 'id="dados-comandos"')

    def test_execucao_usa_radios_para_modo(self):
        resp = self.client.get(reverse('execucao'))
        self.assertContains(resp, 'type="radio" class="btn-check" id="modo-sala" name="modo-execucao"')
        self.assertContains(resp, 'type="radio" class="btn-check" id="modo-maquina" name="modo-execucao"')

    def test_execucao_contem_link_terminal(self):
        resp = self.client.get(reverse('execucao'))
        self.assertContains(resp, reverse('terminal'))
        self.assertContains(resp, 'Terminal')

    def test_execucao_contem_preview_comando(self):
        resp = self.client.get(reverse('execucao'))
        self.assertContains(resp, 'id="preview-comando"')
        self.assertContains(resp, 'id="preview-linux"')
        self.assertContains(resp, 'id="preview-windows"')

    def test_execucao_json_comandos_inclui_comando(self):
        resp = self.client.get(reverse('execucao'))
        self.assertContains(resp, 'apt update')

    def test_biblioteca_200(self):
        resp = self.client.get(reverse('biblioteca'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Atualizar')
        self.assertContains(
            resp,
            f'<a href="{reverse("criar_comando")}" class="btn btn-primary fw-bold px-4">'
            '<i class="bi bi-plus-lg me-1" aria-hidden="true"></i> Novo Script</a>',
            html=True,
        )

    def test_biblioteca_grade_tem_busca_e_badges(self):
        Comando.objects.create(
            nome='Desligar', comando_linux='', comando_windows='shutdown /s /t 0'
        )
        resp = self.client.get(reverse('biblioteca'))
        self.assertContains(resp, 'id="buscaScript"')
        self.assertContains(resp, 'data-script-card')
        self.assertContains(resp, 'id="linhaSemResultadoScript"')
        self.assertContains(resp, 'bg-success-subtle text-success-emphasis')
        self.assertContains(resp, 'bg-primary-subtle text-primary-emphasis')

    def test_biblioteca_vazia_mostra_empty_state_sem_busca(self):
        Comando.objects.all().delete()
        resp = self.client.get(reverse('biblioteca'))
        self.assertContains(resp, 'Nenhum script cadastrado ainda.')
        self.assertNotContains(resp, 'id="buscaScript"')

    def test_lista_salas_200(self):
        resp = self.client.get(reverse('lista_salas'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Lab 1')
        self.assertContains(resp, '/salas/nova/')

    def test_navbar_contem_areas(self):
        resp = self.client.get(reverse('home'))
        self.assertContains(resp, '> Biblioteca')
        self.assertContains(resp, '> Execução')
        self.assertContains(resp, '> Salas')

    def test_terminal_contem_modal_confirmacao(self):
        resp = self.client.get(reverse('terminal'))
        self.assertContains(resp, 'id="modalConfirmarExecucao"')
        self.assertContains(resp, 'id="conf-comando"')

    def test_terminal_usa_radios_para_modo(self):
        resp = self.client.get(reverse('terminal'))
        self.assertContains(resp, 'type="radio" class="btn-check" id="modo-sala" name="modo-execucao"')
        self.assertContains(resp, 'type="radio" class="btn-check" id="modo-maquina" name="modo-execucao"')

    def test_criar_sala_200(self):
        resp = self.client.get(reverse('criar_sala'))
        self.assertEqual(resp.status_code, 200)

    def test_criar_maquina_200(self):
        resp = self.client.get(reverse('criar_maquina'))
        self.assertEqual(resp.status_code, 200)

    def test_criar_maquina_na_sala_200(self):
        resp = self.client.get(reverse('criar_maquina_sala', args=[self.sala.id]))
        self.assertEqual(resp.status_code, 200)

    def test_criar_comando_200(self):
        resp = self.client.get(reverse('criar_comando'))
        self.assertEqual(resp.status_code, 200)

    def test_editar_comando_200(self):
        resp = self.client.get(reverse('editar_comando', args=[self.comando.id]))
        self.assertEqual(resp.status_code, 200)

    def test_sala_detail_200(self):
        resp = self.client.get(reverse('sala_detail', args=[self.sala.id]))
        self.assertEqual(resp.status_code, 200)

    def test_sala_detail_tem_busca_por_nome(self):
        resp = self.client.get(reverse('sala_detail', args=[self.sala.id]))
        self.assertContains(resp, 'id="buscaMaquina"')
        self.assertContains(resp, 'js/maquinas-filtro.js')
        self.assertContains(resp, f'data-nome="{self.maquina.nome.lower()}"')

    def test_sala_sem_maquinas_nao_mostra_busca(self):
        sala_vazia = Sala.objects.create(nome='Sala Vazia')
        resp = self.client.get(reverse('sala_detail', args=[sala_vazia.id]))
        self.assertContains(resp, 'Inventário de Máquinas')
        self.assertNotContains(resp, 'id="buscaMaquina"')

    def test_titulos_de_aba_sao_distintos(self):
        casos = {
            'home': 'NCC | Dashboard',
            'biblioteca': 'NCC | Biblioteca de Scripts',
            'execucao': 'NCC | Execução',
            'terminal': 'NCC | Terminal',
            'monitor': 'NCC | Monitor',
            'lista_salas': 'NCC | Salas',
        }
        for url_name, titulo in casos.items():
            with self.subTest(url_name=url_name):
                resp = self.client.get(reverse(url_name))
                self.assertContains(resp, f'<title>{titulo}</title>')

    def test_cabecalhos_padrao_ncc(self):
        casos = [
            ('home', [], 'ncc@ip', 'Dashboard'),
            ('biblioteca', [], 'ncc@lib', 'Biblioteca'),
            ('execucao', [], 'ncc@exec', 'Execução'),
            ('terminal', [], 'ncc@term', 'Terminal'),
            ('monitor', [], 'ncc@mon', 'Monitor'),
            ('lista_salas', [], 'ncc@lab', 'Salas'),
            ('database', [], 'ncc@db', 'Database'),
            ('criar_sala', [], 'ncc@lab', 'Nova Sala'),
            ('criar_comando', [], 'ncc@lib', 'Novo Script'),
            ('criar_maquina', [], 'ncc@lab', 'Nova Máquina'),
            ('criar_maquina_sala', [self.sala.id], 'ncc@lab', 'Nova Máquina'),
        ]
        for url_name, args, handle, destaque in casos:
            with self.subTest(url_name=url_name):
                resp = self.client.get(reverse(url_name, args=args))
                self.assertContains(resp, handle)
                self.assertContains(
                    resp, f'<h1 class="h2 fw-bold mb-0">{destaque}</h1>', html=True
                )

    def test_cabecalhos_dinamicos(self):
        resp = self.client.get(reverse('sala_detail', args=[self.sala.id]))
        self.assertContains(resp, '<h1 class="h2 fw-bold mb-0">Lab 1</h1>', html=True)
        self.assertContains(resp, 'máquinas vinculadas a este setor.')

        resp = self.client.get(reverse('editar_comando', args=[self.comando.id]))
        self.assertContains(resp, '<h1 class="h2 fw-bold mb-0">Atualizar</h1>', html=True)

        resp = self.client.get(
            reverse('editar_maquina', args=[self.sala.id, self.maquina.id])
        )
        self.assertContains(resp, '<h1 class="h2 fw-bold mb-0">PC1</h1>', html=True)


class LimparExecucoesTests(TestCase):
    def setUp(self):
        self.client = Client()
        user = User.objects.create_user(username='admin', password='x')
        self.client.force_login(user)
        self.sala = Sala.objects.create(nome='Lab 1')
        self.maquina = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55', tipo_os='debian'
        )

    def _execucao(self, status='concluido'):
        return Execucao.objects.create(
            comando=None, sala=self.sala, status=status,
            total_maquinas=1, comando_texto='hostname', os_alvo='debian'
        )

    def test_limpar_requer_post(self):
        resp = self.client.get(reverse('limpar_execucoes'))
        self.assertEqual(resp.status_code, 405)

    def test_limpar_requer_login(self):
        self.client.logout()
        resp = self.client.post(reverse('limpar_execucoes'))
        self.assertEqual(resp.status_code, 302)

    def test_limpar_apaga_finalizadas_e_mantem_em_andamento(self):
        finalizada = self._execucao(status='concluido')
        falha = self._execucao(status='falha')
        cancelada = self._execucao(status='cancelado')
        em_andamento = self._execucao(status='em_andamento')
        pendente = self._execucao(status='pendente')

        resp = self.client.post(reverse('limpar_execucoes'))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['dados']['removidas'], 3)
        restantes = set(Execucao.objects.values_list('id', flat=True))
        self.assertEqual(restantes, {em_andamento.id, pendente.id})
        self.assertFalse(
            Execucao.objects.filter(
                id__in=[finalizada.id, falha.id, cancelada.id]
            ).exists()
        )

    def test_limpar_remove_resultados_cascata(self):
        execucao = self._execucao(status='concluido')
        ResultadoMaquina.objects.create(
            execucao=execucao, maquina=self.maquina,
            status='sucesso', progresso='concluido'
        )

        resp = self.client.post(reverse('limpar_execucoes'))

        self.assertEqual(resp.json()['dados']['removidas'], 1)
        self.assertEqual(ResultadoMaquina.objects.count(), 0)

    def test_limpar_sem_historico_retorna_zero(self):
        resp = self.client.post(reverse('limpar_execucoes'))
        self.assertEqual(resp.json()['dados']['removidas'], 0)

    def test_paginas_exibem_botao_e_modal_limpeza(self):
        self._execucao(status='concluido')
        for nome_url in ('home', 'execucao'):
            resp = self.client.get(reverse(nome_url))
            self.assertContains(resp, 'id="btnLimparHistorico"')
            self.assertContains(resp, 'id="modalLimparHistorico"')
            self.assertContains(resp, 'Apagar histórico')

    def test_botao_oculto_sem_historico(self):
        resp = self.client.get(reverse('home'))
        self.assertNotContains(resp, 'id="btnLimparHistorico"')
        self.assertContains(resp, 'id="modalLimparHistorico"')


class CancelarExecucaoTests(TestCase):
    def setUp(self):
        self.client = Client()
        user = User.objects.create_user(username='admin', password='x')
        self.client.force_login(user)
        self.sala = Sala.objects.create(nome='Lab 1')

    def _execucao(self, status='em_andamento'):
        return Execucao.objects.create(
            comando=None, sala=self.sala, status=status, total_maquinas=1
        )

    def test_cancela_execucao_em_andamento(self):
        execucao = self._execucao()
        resp = self.client.post(reverse('cancelar_execucao', args=[execucao.id]))
        self.assertEqual(resp.status_code, 200)
        execucao.refresh_from_db()
        self.assertTrue(execucao.cancelado)

    def test_cancela_execucao_pendente(self):
        execucao = self._execucao(status='pendente')
        resp = self.client.post(reverse('cancelar_execucao', args=[execucao.id]))
        self.assertEqual(resp.status_code, 200)
        execucao.refresh_from_db()
        self.assertTrue(execucao.cancelado)

    def test_cancela_execucao_finalizada_retorna_409(self):
        execucao = self._execucao(status='concluido')
        resp = self.client.post(reverse('cancelar_execucao', args=[execucao.id]))
        self.assertEqual(resp.status_code, 409)
        execucao.refresh_from_db()
        self.assertFalse(execucao.cancelado)

    def test_cancela_execucao_metodo_invalido(self):
        execucao = self._execucao()
        resp = self.client.get(reverse('cancelar_execucao', args=[execucao.id]))
        self.assertEqual(resp.status_code, 405)


class WorkerCancelamentoTests(TestCase):
    def setUp(self):
        self.sala = Sala.objects.create(nome='Lab 1')
        self.maquina = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55', tipo_os='debian'
        )

    def _execucao_cancelada(self):
        execucao = Execucao.objects.create(
            comando=None, sala=self.sala, status='em_andamento',
            total_maquinas=1, cancelado=True
        )
        return ResultadoMaquina.objects.create(
            execucao=execucao, maquina=self.maquina,
            status='pendente', progresso='pendente'
        )

    def test_execucao_cancelada_helper(self):
        resultado = self._execucao_cancelada()
        self.assertTrue(_execucao_cancelada(resultado.id))

    def test_worker_aborta_sem_tocar_rede(self):
        resultado = self._execucao_cancelada()
        with mock.patch('core.executor.garantir_maquina_ligada') as mock_garantir:
            res = worker(
                self.maquina, None, {}, resultado_id=resultado.id,
                os_alvo='debian', comando_texto='whoami'
            )
        self.assertEqual(res['status'], 'cancelado')
        mock_garantir.assert_not_called()
        resultado.refresh_from_db()
        self.assertEqual(resultado.status, 'cancelado')
        self.assertEqual(resultado.progresso, 'concluido')

    def test_execucao_nao_cancelada_segue_normal(self):
        self.assertFalse(_execucao_cancelada(-1))


class PortaSshExecucaoTests(TestCase):
    def setUp(self):
        self.sala = Sala.objects.create(nome='Lab 1')
        self.maquina = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55',
            tipo_os='windows', ultimo_ip='10.0.0.9', porta_ssh=2222,
        )
        self.maquina_padrao = Maquina.objects.create(
            nome='PC2', mac_address='00:11:22:33:44:66',
            tipo_os='windows', ultimo_ip='10.0.0.10',
        )

    def _windows_sem_icmp(self):
        """Ping falha, mas a porta SSH responde (firewall bloqueia ICMP)."""
        return (
            mock.patch('core.utils.platform.system', return_value='Windows'),
            mock.patch('core.utils.subprocess.run',
                       return_value=_resultado_ping(returncode=1)),
            mock.patch('core.utils.socket.create_connection'),
        )

    def test_garantir_maquina_ligada_nao_envia_wol_quando_so_a_porta_responde(self):
        sistema, ping, conexao = self._windows_sem_icmp()
        with sistema, ping, conexao, \
             mock.patch('core.executor.enviar_wol') as mock_wol:
            online, mensagem, wol_enviado, ttl = garantir_maquina_ligada(
                '10.0.0.9', '00:11:22:33:44:55', porta_ssh=2222
            )

        self.assertTrue(online)
        self.assertFalse(wol_enviado)
        self.assertIsNone(ttl)
        mock_wol.assert_not_called()

    def test_garantir_maquina_ligada_envia_wol_quando_nada_responde(self):
        sistema, ping, _ = self._windows_sem_icmp()
        with sistema, ping, \
             mock.patch('core.utils.socket.create_connection',
                        side_effect=OSError('recusada')), \
             mock.patch('core.executor.enviar_wol',
                        return_value=(False, 'MAC inválido')) as mock_wol:
            online, mensagem, wol_enviado, ttl = garantir_maquina_ligada(
                '10.0.0.9', '00:11:22:33:44:55', porta_ssh=2222
            )

        self.assertFalse(online)
        self.assertFalse(wol_enviado)
        mock_wol.assert_called_once()

    def test_worker_conecta_ssh_na_porta_configurada(self):
        sistema, ping, conexao = self._windows_sem_icmp()
        with sistema, ping, conexao, \
             mock.patch('core.executor.paramiko.SSHClient') as mock_cls:
            cliente = mock_cls.return_value
            cliente.exec_command.return_value = (
                io.BytesIO(b''), io.BytesIO(b'PC1'), io.BytesIO(b'')
            )
            res = worker(
                self.maquina, None, {'00:11:22:33:44:55': '10.0.0.9'},
                os_alvo='windows', comando_texto='whoami'
            )

        self.assertEqual(res['status'], 'sucesso')
        self.assertEqual(res['output'], 'PC1')
        self.assertEqual(cliente.connect.call_args.kwargs['port'], 2222)

    def test_worker_usa_porta_22_quando_nao_configurada(self):
        sistema, ping, conexao = self._windows_sem_icmp()
        with sistema, ping, conexao, \
             mock.patch('core.executor.paramiko.SSHClient') as mock_cls:
            cliente = mock_cls.return_value
            cliente.exec_command.return_value = (
                io.BytesIO(b''), io.BytesIO(b'PC2'), io.BytesIO(b'')
            )
            res = worker(
                self.maquina_padrao, None, {'00:11:22:33:44:66': '10.0.0.10'},
                os_alvo='windows', comando_texto='whoami'
            )

        self.assertEqual(res['status'], 'sucesso')
        self.assertEqual(cliente.connect.call_args.kwargs['port'], 22)

    def test_worker_repassa_porta_ssh_para_garantir_maquina_ligada(self):
        sistema, ping, conexao = self._windows_sem_icmp()
        with sistema, ping, conexao, \
             mock.patch('core.executor.garantir_maquina_ligada',
                        return_value=(True, None, False, None)) as mock_garantir, \
             mock.patch('core.executor.paramiko.SSHClient') as mock_cls:
            mock_cls.return_value.exec_command.return_value = (
                io.BytesIO(b''), io.BytesIO(b'PC1'), io.BytesIO(b'')
            )
            worker(
                self.maquina, None, {}, os_alvo='windows', comando_texto='whoami'
            )

        self.assertEqual(
            mock_garantir.call_args.kwargs['porta_ssh'], 2222
        )


class EstatisticasTests(TestCase):
    def _resultado(self, execucao, maquina, status):
        return ResultadoMaquina.objects.create(
            execucao=execucao, maquina=maquina,
            status=status, progresso='concluido',
        )

    def test_sem_dados_retorna_zeros(self):
        stats = estatisticas_execucoes()
        self.assertEqual(stats['total_execucoes'], 0)
        self.assertEqual(stats['total_resultados'], 0)
        self.assertEqual(stats['taxa_sucesso'], 0.0)
        self.assertEqual(stats['taxa_falha'], 0.0)
        self.assertEqual(stats['por_sala'], [])
        self.assertIsNone(stats['melhor_sala'])
        self.assertIsNone(stats['pior_sala'])

    def test_taxas_e_ranking_por_sala(self):
        sala_a = Sala.objects.create(nome='Lab A')
        sala_b = Sala.objects.create(nome='Lab B')
        execucao = Execucao.objects.create(sala=sala_a, status='concluido')
        execucao.sala = sala_a
        execucao.save()
        m1 = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55', tipo_os='debian'
        )
        m2 = Maquina.objects.create(
            nome='PC2', mac_address='00:11:22:33:44:66', tipo_os='debian'
        )
        m3 = Maquina.objects.create(
            nome='PC3', mac_address='00:11:22:33:44:77', tipo_os='debian'
        )
        sala_a.maquinas.add(m1, m2)
        sala_b.maquinas.add(m3)
        self._resultado(execucao, m1, 'sucesso')
        self._resultado(execucao, m2, 'sucesso')
        execucao2 = Execucao.objects.create(sala=sala_b, status='falha')
        self._resultado(execucao2, m3, 'offline')

        stats = estatisticas_execucoes()
        self.assertEqual(stats['total_resultados'], 3)
        self.assertEqual(stats['sucessos'], 2)
        self.assertEqual(stats['falhas'], 1)
        self.assertEqual(stats['taxa_sucesso'], 66.7)
        self.assertEqual(stats['taxa_falha'], 33.3)
        self.assertEqual(stats['melhor_sala']['sala_nome'], 'Lab A')
        self.assertEqual(stats['pior_sala']['sala_nome'], 'Lab B')

    def test_falha_inclui_erro_offline_e_cancelado(self):
        sala = Sala.objects.create(nome='Lab 1')
        execucao = Execucao.objects.create(sala=sala, status='concluido')
        for i, status in enumerate(['sucesso', 'erro', 'offline', 'cancelado']):
            maquina = Maquina.objects.create(
                nome=f'PC{i}', mac_address=f'00:11:22:33:44:{50 + i:02d}',
                tipo_os='debian',
            )
            self._resultado(execucao, maquina, status)

        stats = estatisticas_execucoes()
        self.assertEqual(stats['sucessos'], 1)
        self.assertEqual(stats['falhas'], 3)
        self.assertEqual(stats['taxa_sucesso'], 25.0)

    def test_maquinas_avulsas_fora_da_estatistica(self):
        sala = Sala.objects.create(nome='Lab 1')
        exec_sala = Execucao.objects.create(sala=sala, status='concluido')
        exec_avulsa = Execucao.objects.create(sala=None, status='concluido')
        maquina_sala = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55', tipo_os='debian'
        )
        maquina_avulsa = Maquina.objects.create(
            nome='PC2', mac_address='00:11:22:33:44:66', tipo_os='debian'
        )
        self._resultado(exec_sala, maquina_sala, 'sucesso')
        self._resultado(exec_avulsa, maquina_avulsa, 'erro')

        stats = estatisticas_execucoes()
        self.assertEqual(stats['total_resultados'], 1)
        self.assertEqual(stats['sucessos'], 1)
        self.assertEqual(stats['falhas'], 0)
        self.assertEqual(len(stats['por_sala']), 1)
        self.assertEqual(stats['por_sala'][0]['sala_nome'], 'Lab 1')

    def test_dashboard_expoe_estatisticas(self):
        client = Client()
        user = User.objects.create_user(username='admin', password='x')
        client.force_login(user)
        sala = Sala.objects.create(nome='Lab 1')
        maquina = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55', tipo_os='debian'
        )
        sala.maquinas.add(maquina)
        execucao = Execucao.objects.create(sala=sala, status='concluido')
        self._resultado(execucao, maquina, 'sucesso')

        resp = client.get(reverse('home'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Desempenho das Execuções')
        self.assertContains(resp, 'id="dados-estatisticas"')
        self.assertContains(resp, 'Lab 1')


class DatabaseTests(TestCase):
    def setUp(self):
        self.client = Client()
        user = User.objects.create_user(username='admin', password='x')
        self.client.force_login(user)
        _, self.tmp_db = tempfile.mkstemp(suffix='.sqlite3')
        conn = sqlite3.connect(self.tmp_db)
        conn.execute('CREATE TABLE IF NOT EXISTS teste (id INTEGER)')
        conn.commit()
        conn.close()
        self._patch = mock.patch(
            'core.views.gerencia._caminho_banco', return_value=self.tmp_db
        )
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        try:
            os.unlink(self.tmp_db)
        except OSError:
            pass

    def test_database_200(self):
        resp = self.client.get(reverse('database'))
        self.assertEqual(resp.status_code, 200)

    def test_database_mostra_infos_e_download(self):
        resp = self.client.get(reverse('database'))
        self.assertContains(resp, 'Database')
        self.assertContains(resp, 'Baixar banco de dados')
        self.assertContains(resp, reverse('download_database'))
        self.assertContains(resp, self.tmp_db)

    def test_database_mostra_data_modificacao(self):
        esperado = datetime.fromtimestamp(os.stat(self.tmp_db).st_mtime)
        resp = self.client.get(reverse('database'))
        self.assertContains(resp, esperado.strftime('%d/%m/%Y'))

    def test_download_database_retorna_arquivo(self):
        resp = self.client.get(reverse('download_database'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/x-sqlite3')
        self.assertIn('attachment', resp['Content-Disposition'])
        self.assertIn('netcommander.db.sqlite3', resp['Content-Disposition'])
        conteudo = b''.join(resp.streaming_content)
        self.assertTrue(len(conteudo) > 0)


class MonitorTests(TestCase):
    def setUp(self):
        self.client = Client()
        user = User.objects.create_user(username='admin', password='x')
        self.client.force_login(user)
        self.sala = Sala.objects.create(nome='Lab 1')
        self.maquina = Maquina.objects.create(
            nome='PC1', mac_address='00:11:22:33:44:55', tipo_os='debian',
            ultimo_ip='10.0.0.9',
        )
        self.sala.maquinas.add(self.maquina)

    def test_pagina_monitor_requer_login(self):
        self.client.logout()
        resp = self.client.get(reverse('monitor'))
        self.assertEqual(resp.status_code, 302)

    def test_pagina_monitor_200(self):
        resp = self.client.get(reverse('monitor'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Lab 1')

    def test_api_monitor_requer_post(self):
        resp = self.client.get(reverse('monitor_status'))
        self.assertEqual(resp.status_code, 405)

    def test_api_monitor_sem_sala_retorna_400(self):
        resp = self.client.post(reverse('monitor_status'), {})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.json()['ok'])

    def test_api_monitor_sala_inexistente_retorna_404(self):
        resp = self.client.post(reverse('monitor_status'), {'sala': 9999})
        self.assertEqual(resp.status_code, 404)

    def test_retorna_online_e_offline_com_resumo(self):
        sem_ip = Maquina.objects.create(
            nome='PC2', mac_address='00:11:22:33:44:66', tipo_os='windows'
        )
        self.sala.maquinas.add(sem_ip)

        with mock.patch('core.monitor.scan_arp', return_value={}), \
             mock.patch('core.monitor.maquina_esta_online', return_value=(True, 64)):
            resp = self.client.post(
                reverse('monitor_status'), {'sala': self.sala.id}
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['ok'])
        dados = payload['dados']
        self.assertEqual(dados['sala'], 'Lab 1')
        self.assertEqual(dados['total'], 2)
        self.assertEqual(dados['online'], 1)
        self.assertEqual(dados['offline'], 1)

        pc1 = next(r for r in dados['resultados'] if r['maquina'] == 'PC1')
        self.assertTrue(pc1['online'])
        self.assertEqual(pc1['ip'], '10.0.0.9')
        self.assertEqual(pc1['motivo'], '')

        pc2 = next(r for r in dados['resultados'] if r['maquina'] == 'PC2')
        self.assertFalse(pc2['online'])
        self.assertIn('Sem IP', pc2['motivo'])

    def test_maquina_sem_ip_nao_é_verificada_na_rede(self):
        self.maquina.ultimo_ip = None
        self.maquina.save()

        with mock.patch('core.monitor.scan_arp', return_value={}), \
             mock.patch('core.monitor.maquina_esta_online') as mock_online:
            resp = self.client.post(
                reverse('monitor_status'), {'sala': self.sala.id}
            )

        mock_online.assert_not_called()
        resultado = resp.json()['dados']['resultados'][0]
        self.assertFalse(resultado['online'])
        self.assertEqual(resultado['ip'], '')

    def test_usa_ip_do_arp_cache_quando_nao_há_ultimo_ip(self):
        self.maquina.ultimo_ip = None
        self.maquina.save()
        arp = {'00:11:22:33:44:55': '10.0.0.77'}

        with mock.patch('core.monitor.scan_arp', return_value=arp), \
             mock.patch('core.monitor.maquina_esta_online', return_value=(True, 64)) as mock_online:
            resp = self.client.post(
                reverse('monitor_status'), {'sala': self.sala.id}
            )

        resultado = resp.json()['dados']['resultados'][0]
        self.assertEqual(resultado['ip'], '10.0.0.77')
        mock_online.assert_called_once_with('10.0.0.77', self.maquina.porta_ssh)

    def test_sala_sem_maquinas_retorna_lista_vazia(self):
        vazia = Sala.objects.create(nome='Lab vazio')
        resp = self.client.post(reverse('monitor_status'), {'sala': vazia.id})
        dados = resp.json()['dados']
        self.assertEqual(dados['total'], 0)
        self.assertEqual(dados['resultados'], [])
