import json
import os
import sqlite3
import tempfile
from datetime import datetime

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import ensure_csrf_cookie

from core.forms import ComandoForm, MaquinaForm, SalaForm
from execucoes.models import Comando
from maquinas.models import Maquina
from salas.models import Sala


@login_required
def lista_salas(request):
    salas = Sala.objects.prefetch_related('maquinas').all()
    return render(request, "salas/lista_salas.html", {
        "titulo": "NCC | Salas",
        "salas": salas,
        "criar_sala_url": reverse('criar_sala'),
    })


@login_required
def biblioteca(request):
    comandos = Comando.objects.all().order_by('nome')
    return render(request, "core/biblioteca.html", {
        "titulo": "NCC | Biblioteca de Scripts",
        "comandos": comandos,
        "acao_criar_comando": reverse('criar_comando'),
    })


@login_required
def criar_sala(request):
    form = SalaForm(request.POST or None)
    if form.is_valid():
        sala = form.save()
        return redirect("sala_detail", sala_id=sala.id)

    return render(request, "salas/criar_sala.html", {
        "titulo": "NCC | Nova Sala",
        "form": form,
    })


@ensure_csrf_cookie
@login_required
def sala_detail(request, sala_id):
    sala = get_object_or_404(Sala.objects.prefetch_related('maquinas'), id=sala_id)
    maquinas = list(sala.maquinas.all().order_by('nome'))
    posicoes = sala.mapa_maquinas or {}
    mapa = []
    for maquina in maquinas:
        indice = posicoes.get(str(maquina.id))
        mapa.append({"id": maquina.id, "nome": maquina.nome, "indice": indice})
    acoes_header = [
        {
            'url': reverse('criar_maquina_sala', args=[sala.id]),
            'label': 'Nova Máquina',
            'icone': 'bi-plus-circle-fill',
            'cor': 'btn-success',
        },
    ]
    return render(request, "salas/sala_detail.html", {
        "titulo": f"NCC | Sala {sala.nome}",
        "sala": sala,
        "subtitulo_header": f"{sala.maquinas.count()} máquinas vinculadas a este setor.",
        "acoes_header": acoes_header,
        "mapa_json": mapa,
    })


@login_required
def salvar_mapa_sala(request, sala_id):
    if request.method != 'POST':
        return JsonResponse({"ok": False, "erros": ["Método inválido."]}, status=405)
    sala = get_object_or_404(Sala, id=sala_id)
    try:
        posicoes = json.loads(request.body).get('posicoes')
    except (json.JSONDecodeError, AttributeError, TypeError):
        return JsonResponse({"ok": False, "erros": ["Mapa inválido."]}, status=400)
    if not isinstance(posicoes, dict):
        return JsonResponse({"ok": False, "erros": ["Mapa inválido."]}, status=400)
    ids_sala = {str(pk) for pk in sala.maquinas.values_list('id', flat=True)}
    if set(posicoes) - ids_sala:
        return JsonResponse({"ok": False, "erros": ["O mapa contém máquinas fora desta sala."]}, status=400)
    indices = list(posicoes.values())
    if any(type(i) is not int or i < 0 or i >= 100 for i in indices) or len(indices) != len(set(indices)):
        return JsonResponse({"ok": False, "erros": ["Cada máquina deve ocupar uma célula única da grade 10×10."]}, status=400)
    sala.mapa_maquinas = posicoes
    sala.save(update_fields=['mapa_maquinas'])
    return JsonResponse({"ok": True, "dados": {"posicoes": posicoes}})


@login_required
def criar_maquina(request, sala_id=None):
    sala = None
    if sala_id:
        sala = get_object_or_404(Sala, id=sala_id)

    form = MaquinaForm(request.POST or None)
    if form.is_valid():
        maquina = form.save()

        if sala:
            sala.maquinas.add(maquina)
            return redirect("sala_detail", sala_id=sala.id)

        return redirect("lista_salas")

    return render(request, "maquinas/criar_maquina.html", {
        "titulo": "NCC | Nova Máquina",
        "form": form,
        "sala": sala,
        "destaque_header": "Nova Máquina",
        "subtitulo_header": (
            f"Cadastro na sala {sala.nome}." if sala
            else "Cadastro avulso, sem vínculo com sala."
        ),
    })


@login_required
def criar_comando(request):
    form = ComandoForm(request.POST or None)
    if form.is_valid():
        form.save()
        return redirect("biblioteca")
    return render(request, "comandos/criar_comando.html", {
        "titulo": "NCC | Novo Script",
        "form": form,
    })


@login_required
def editar_maquina(request, maquina_id, sala_id):
    maquina = get_object_or_404(Maquina, id=maquina_id)
    sala = get_object_or_404(Sala, id=sala_id)

    form = MaquinaForm(request.POST or None, instance=maquina)

    if form.is_valid():
        form.save()
        return redirect("sala_detail", sala_id=sala.id)

    return render(request, "maquinas/criar_maquina.html", {
        "titulo": f"NCC | Editar {maquina.nome}",
        "form": form,
        "sala": sala,
        "editando": True,
        "destaque_header": maquina.nome,
        "subtitulo_header": f"Edição dos dados na sala {sala.nome}.",
    })


@login_required
def editar_comando(request, comando_id):
    comando = get_object_or_404(Comando, id=comando_id)

    form = ComandoForm(request.POST or None, instance=comando)

    if form.is_valid():
        form.save()
        return redirect('biblioteca')

    return render(request, 'core/editar_comando.html', {
        "titulo": f"NCC | Editar {comando.nome}",
        'form': form,
        'comando': comando
    })


@login_required
def remover_maquina(request, sala_id, maquina_id):
    sala = get_object_or_404(Sala, id=sala_id)
    maquina = get_object_or_404(Maquina, id=maquina_id)

    if request.method == 'POST':
        maquina.delete()
        return redirect('sala_detail', sala_id=sala.id)

    return redirect('sala_detail', sala_id=sala.id)


@login_required
def deletar_comando(request, comando_id):
    comando = get_object_or_404(Comando, id=comando_id)
    if request.method == 'POST':
        comando.delete()
        return JsonResponse({"ok": True})
    return JsonResponse({"ok": False, "erros": ["Método inválido."]}, status=405)


def _caminho_banco():
    return str(settings.DATABASES['default']['NAME'])


@login_required
def database(request):
    caminho = _caminho_banco()
    tamanho = None
    modificacao = None
    if os.path.exists(caminho):
        stat = os.stat(caminho)
        tamanho = stat.st_size
        modificacao = datetime.fromtimestamp(stat.st_mtime)
    return render(request, "core/database.html", {
        "titulo": "NCC | Database",
        "caminho_banco": caminho,
        "tamanho_banco": tamanho,
        "modificacao_banco": modificacao,
        "download_url": reverse('download_database'),
    })


def _iter_arquivo_seguro(tmp_path):
    try:
        with open(tmp_path, 'rb') as arquivo:
            while True:
                bloco = arquivo.read(8192)
                if not bloco:
                    break
                yield bloco
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


@login_required
def download_database(request):
    caminho = _caminho_banco()
    if not os.path.exists(caminho):
        raise Http404("Banco de dados não encontrado.")

    fd, tmp_path = tempfile.mkstemp(suffix='.sqlite3', prefix='nc_backup_')
    os.close(fd)
    try:
        with sqlite3.connect(caminho) as origem, sqlite3.connect(tmp_path) as destino:
            origem.backup(destino)
    except sqlite3.Error:
        os.unlink(tmp_path)
        raise Http404("Não foi possível gerar o backup do banco de dados.")

    resposta = StreamingHttpResponse(
        _iter_arquivo_seguro(tmp_path),
        content_type='application/x-sqlite3',
    )
    resposta['Content-Disposition'] = (
        'attachment; filename="netcommander.db.sqlite3"'
    )
    resposta['Content-Length'] = os.path.getsize(tmp_path)
    return resposta
