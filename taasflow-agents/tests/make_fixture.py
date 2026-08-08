#!/usr/bin/env python3
"""Generate a realistic brief-input.json with dates relative to now, so the
age arithmetic in build_prompt.py is actually exercised.

    make_fixture.py [out.json] [--busy]

--busy floods every source past its cap, which is how you test that the brief
truncates instead of scrolling (test plan step 3).
"""
import json
import sys
from datetime import datetime, timedelta, timezone

BRT = timezone(timedelta(hours=-3))
NOW = datetime.now(timezone.utc).replace(microsecond=0)
BUSY = "--busy" in sys.argv
OUT = next((a for a in sys.argv[1:] if not a.startswith("--")), "tests/fixtures/brief-input.json")


def z(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(h):
    return z(NOW - timedelta(hours=h))


def ahead(h):
    return z(NOW + timedelta(hours=h))


mail = [
    {
        "id": "m1", "subject": "RE: Plano de mídia setembro — aguardando aprovação",
        "received": ago(13.5), "from": "marcia@esl.com.br", "from_name": "Márcia Rocha",
        "to": ["john@taasflow.com"], "cc": [], "unread": True, "flagged": True,
        "importance": "high", "hasAttachments": False, "thread": "t-esl-1",
        "preview": "John, o veículo pediu confirmação até amanhã de manhã senão perdemos a "
                   "janela de setembro. Precisamos do aceite do plano hoje.",
    },
    {
        "id": "m2", "subject": "Invoice #2291 overdue — 14 days", "received": ago(9),
        "from": "billing@metaplatforms.com", "from_name": "Meta Billing",
        "to": ["john@taasflow.com"], "cc": [], "unread": True, "flagged": False,
        "importance": "normal", "hasAttachments": True, "thread": "t-meta",
        "preview": "Your ad account 118-442 has been paused due to an unpaid balance of "
                   "R$ 8,410.00. Campaigns will remain off until payment clears.",
    },
    {
        "id": "m3", "subject": "novo lead — formulário site (Grupo Vertice)", "received": ago(11),
        "from": "no-reply@taasflow.com", "from_name": "Site", "to": ["john@taasflow.com"],
        "cc": [], "unread": True, "flagged": False, "importance": "normal",
        "hasAttachments": False, "thread": "t-lead",
        "preview": "Nome: Ricardo Alencar · Empresa: Grupo Vertice · Orçamento: 30-50k/mês "
                   "· Mensagem: queremos migrar de agência ainda esse mês.",
    },
    {
        "id": "m4", "subject": "Re: creative review", "received": ago(16),
        "from": "fabiana@taasflow.com", "from_name": "Fabiana", "to": ["john@taasflow.com"],
        "cc": [], "unread": False, "flagged": False, "importance": "normal",
        "hasAttachments": False, "thread": "t-esl-1",
        "preview": "Deck está pronto, só falta a página de pricing que depende do John.",
    },
    {
        "id": "m5", "subject": "Newsletter: 12 growth hacks you must try", "received": ago(7),
        "from": "news@growthdaily.io", "from_name": "Growth Daily", "to": ["john@taasflow.com"],
        "cc": [], "unread": True, "flagged": False, "importance": "low",
        "hasAttachments": False, "thread": "t-news", "preview": "Number 7 will shock you.",
    },
]

teams = [
    {"id": "c1", "chat": "ch-fab", "created": ago(14), "from": "Fabiana Lima", "from_id": "u-fab",
     "mentions": ["John"], "text": "John, a ESL cobrou o plano de mídia de novo. Sem o aceite "
                                   "eu não consigo subir as campanhas segunda."},
    {"id": "c2", "chat": "ch-kaio", "created": ago(12), "from": "Kaio Souza", "from_id": "u-kaio",
     "mentions": [], "text": "Subi o relatório do Example. Falta o número de CAC que o cliente "
                             "pediu, vou puxar amanhã cedo."},
    {"id": "c3", "chat": "ch-ops", "created": ago(2), "from": "Fabiana Lima", "from_id": "u-fab",
     "mentions": [], "text": "bom dia! começando pelo criativo da ESL"},
]

slack = [
    {"channel": "cliente-esl", "user": "marcia.esl", "ts": "1.0", "at": ago(15),
     "text": "@john conseguem confirmar o plano hoje? o veículo trava amanhã 12h",
     "permalink": "", "via": "history", "mentions_me": True},
    {"channel": "interno-ads", "user": "kaio", "ts": "2.0", "at": ago(10),
     "text": "conta de anúncio da Meta caiu de novo, acho que é billing",
     "permalink": "", "via": "history", "mentions_me": False},
]

calendar = [
    {"id": "e1", "subject": "ESL — revisão do plano de mídia", "start_utc": ahead(2.5),
     "end_utc": ahead(3.5), "all_day": False, "organizer": "john@taasflow.com",
     "attendees": [
         {"name": "Márcia Rocha", "email": "marcia@esl.com.br", "response": "accepted"},
         {"name": "Fabiana", "email": "fabiana@taasflow.com", "response": "accepted"},
     ],
     "external": 2, "location": "", "online": True,
     "preview": "Fechar plano de setembro e pricing."},
    {"id": "e2", "subject": "1:1 Kaio", "start_utc": ahead(6), "end_utc": ahead(6.5),
     "all_day": False, "organizer": "john@taasflow.com",
     "attendees": [{"name": "Kaio", "email": "kaio@taasflow.com", "response": "none"}],
     "external": 1, "location": "", "online": True, "preview": ""},
]

raid = {
    "tblWorkplan": {"ok": True, "rows": 4, "records": [
        {"Client": "ESL", "Item": "Plano de mídia setembro — aceite do cliente",
         "Owner": "Fabiana", "Due": (NOW + timedelta(hours=20)).strftime("%Y-%m-%d"),
         "Status": "Aguardando cliente"},
        {"Client": "ESL", "Item": "Landing page pricing section", "Owner": "John",
         "Due": (NOW - timedelta(hours=30)).strftime("%Y-%m-%d"), "Status": "Em andamento"},
        {"Client": "Example Client", "Item": "Relatório mensal + CAC", "Owner": "Kaio",
         "Due": (NOW + timedelta(hours=30)).strftime("%Y-%m-%d"), "Status": "Em andamento"},
        {"Client": "Example Client", "Item": "Renovação contrato", "Owner": "John",
         "Due": (NOW + timedelta(days=9)).strftime("%Y-%m-%d"), "Status": "Não iniciado"},
    ]},
    "tblWeeklyRAID": {"ok": True, "rows": 2, "records": [
        {"Client": "ESL", "Type": "Risk", "Description": "Janela de veiculação de setembro "
         "fecha se o aceite não sair", "Severity": "High", "Owner": "John",
         "Status": "Open"},
        {"Client": "Example Client", "Type": "Issue", "Description": "Conta de anúncios "
         "pausada por billing", "Severity": "High", "Owner": "Kaio", "Status": "Open"},
    ]},
    "tblCRM": {"ok": True, "rows": 2, "records": [
        {"Company": "Grupo Vertice", "Stage": "Novo lead", "Value": "40000",
         "Owner": "John", "Next step": "Primeiro contato em 24h"},
        {"Company": "Nova Onda", "Stage": "Proposta enviada", "Value": "18000",
         "Owner": "John", "Next step": "Follow-up"},
    ]},
}

attio = [
    {"id": "t1", "content": "Enviar aceite do plano de mídia ESL", "deadline": ago(28),
     "overdue": True, "assignees": ["Fabiana Lima"], "linked": [],
     "linked_names": ["ESL"]},
    {"id": "t2", "content": "Regularizar billing Meta (conta 118-442)", "deadline": ago(50),
     "overdue": True, "assignees": ["Kaio Souza"], "linked": [], "linked_names": ["Example Client"]},
    {"id": "t3", "content": "Relatório mensal Example", "deadline": ahead(28),
     "overdue": False, "assignees": ["Kaio Souza"], "linked": [], "linked_names": ["Example Client"]},
    {"id": "t4", "content": "Follow-up proposta Nova Onda", "deadline": ago(4),
     "overdue": True, "assignees": ["Fabiana Lima"], "linked": [], "linked_names": ["Nova Onda"]},
]

if BUSY:
    mail += [dict(mail[4], id=f"mb{i}", subject=f"Bulk thread {i}",
                  received=ago(1 + i * 0.1)) for i in range(80)]
    teams += [dict(teams[2], id=f"tb{i}", created=ago(1 + i * 0.05)) for i in range(90)]
    slack += [dict(slack[1], text=f"noise {i}", at=ago(1 + i * 0.05)) for i in range(70)]
    attio += [dict(attio[2], id=f"ab{i}", content=f"Routine task {i}") for i in range(70)]
    for i in range(200):
        raid["tblWorkplan"]["records"].append(
            {"Client": "Example Client", "Item": f"Filler {i}", "Owner": "Kaio",
             "Due": (NOW + timedelta(days=3)).strftime("%Y-%m-%d"), "Status": "Em andamento"})
    raid["tblWorkplan"]["rows"] = len(raid["tblWorkplan"]["records"])


def src(name, items):
    return {"ok": True, "source": name, "count": len(items), "items": items}


doc = {
    "generated_at_utc": z(NOW),
    "generated_at_brt": NOW.astimezone(BRT).strftime("%Y-%m-%d %H:%M -03"),
    "window": {"start_utc": ago(16), "end_utc": z(NOW), "timezone": "America/Sao_Paulo"},
    "clients": json.load(open("config/clients.json"))["clients"],
    "people": {**json.load(open("config/people.json"))["people"],
               "_our_domains": ["taasflow.com"]},
    "sources": {
        "mail": src("mail", mail), "calendar": src("calendar", calendar),
        "teams": src("teams", teams), "slack": src("slack", slack),
        "attio": src("attio", attio),
        "raid": {"ok": True, "source": "raid",
                 "count": sum(t["rows"] for t in raid.values()), "tables": raid},
    },
    "counts": {"mail": len(mail), "calendar": len(calendar), "teams": len(teams),
               "slack": len(slack), "attio": len(attio),
               "raid": sum(t["rows"] for t in raid.values())},
    "warnings": [],
}

with open(OUT, "w") as fh:
    json.dump(doc, fh, ensure_ascii=False, indent=1)
print(f"wrote {OUT} ({'busy' if BUSY else 'normal'} day)")
