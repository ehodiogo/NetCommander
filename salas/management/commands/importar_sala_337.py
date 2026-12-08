import csv
import ipaddress
import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from maquinas.models import Maquina
from salas.models import Sala


CAMPOS_OBRIGATORIOS = {"mac_address", "nome", "ultimo_ip"}
PADRAO_MAC = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")


class Command(BaseCommand):
    help = "Importa computadores Dual Boot para a sala 337 a partir de um CSV."

    def add_arguments(self, parser):
        caminho_padrao = settings.BASE_DIR / "dados" / "sala_337.csv"
        parser.add_argument(
            "csv_path",
            nargs="?",
            default=str(caminho_padrao),
            help="Caminho do CSV (padrão: dados/sala_337.csv).",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        caminho = Path(options["csv_path"])
        if not caminho.is_file():
            raise CommandError(f"Arquivo CSV não encontrado: {caminho}")

        with caminho.open(encoding="utf-8-sig", newline="") as arquivo:
            leitor = csv.DictReader(arquivo)
            campos = set(leitor.fieldnames or [])
            faltantes = CAMPOS_OBRIGATORIOS - campos
            if faltantes:
                raise CommandError(
                    "Cabeçalho CSV inválido. Campos obrigatórios: "
                    "mac_address, nome, ultimo_ip."
                )

            registros = self._ler_registros(leitor)

        sala, sala_criada = Sala.objects.get_or_create(nome="337")
        criadas = 0
        atualizadas = 0
        maquinas = []

        for registro in registros:
            maquina, criada = Maquina.objects.update_or_create(
                mac_address=registro["mac_address"],
                defaults={
                    "nome": registro["nome"],
                    "tipo_os": "dual",
                    "ultimo_ip": registro["ultimo_ip"],
                },
            )
            maquinas.append(maquina)
            criadas += int(criada)
            atualizadas += int(not criada)

        sala.maquinas.add(*maquinas)
        estado_sala = "criada" if sala_criada else "já existia"
        self.stdout.write(self.style.SUCCESS(
            f"Sala 337 {estado_sala}; {criadas} máquinas criadas, "
            f"{atualizadas} atualizadas e {len(maquinas)} associadas."
        ))

    def _ler_registros(self, leitor):
        registros = []
        macs = set()
        for numero_linha, linha in enumerate(leitor, start=2):
            mac = (linha.get("mac_address") or "").strip().lower()
            nome = (linha.get("nome") or "").strip()
            ip = (linha.get("ultimo_ip") or "").strip()
            if not mac and not nome and not ip:
                continue
            if not PADRAO_MAC.fullmatch(mac):
                raise CommandError(f"MAC inválido na linha {numero_linha}: {mac}")
            if mac in macs:
                raise CommandError(f"MAC repetido na linha {numero_linha}: {mac}")
            if not nome:
                raise CommandError(f"Nome ausente na linha {numero_linha}.")
            try:
                ultimo_ip = str(ipaddress.ip_address(ip))
            except ValueError as erro:
                raise CommandError(
                    f"IP inválido na linha {numero_linha}: {ip}"
                ) from erro
            registros.append({
                "mac_address": mac,
                "nome": nome,
                "ultimo_ip": ultimo_ip,
            })
            macs.add(mac)
        if not registros:
            raise CommandError("O CSV não contém computadores para importar.")
        return registros
