#!/usr/bin/env python3
"""
Builds TaaSFlowAgents_1_0_0_0.zip — an unmanaged Power Automate solution
containing the Part 1 flows.

    python3 build.py

Output: ./dist/TaaSFlowAgents_1_0_0_0.zip
        ./src/  (the unpacked solution, for diffing in git)

Import at make.powerautomate.com -> Solutions -> Import solution.
Read ../README.md first — the environment variables in F2.6 must exist
before the import, and several connector actions need a file/team/channel
picked in the designer afterwards.
"""

import json
import os
import shutil
import uuid
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "src")
DIST = os.path.join(HERE, "dist")

PREFIX = "taas"
SOLUTION_NAME = "TaaSFlowAgents"
SOLUTION_DISPLAY = "TaaSFlow Agents"
SOLUTION_VERSION = "1.0.0.0"
PUBLISHER = "taasflow"
PUBLISHER_DISPLAY = "TaaSFlow"

TZ = "E. South America Standard Time"

# Deterministic GUIDs so rebuilds produce the same solution and git diffs stay
# readable. Re-running build.py never orphans the flows you already imported.
NS = uuid.UUID("6f0d2b1e-9a44-4c8e-9b2f-1c7a5e3d8f00")


def guid(name):
    return str(uuid.uuid5(NS, name))


def meta(name):
    return {"operationMetadataId": guid("meta:" + name)}


# --------------------------------------------------------------------------
# Connector helpers
# --------------------------------------------------------------------------

APIS = {
    "sharepointonline": "shared_sharepointonline",
    "office365": "shared_office365",
    "teams": "shared_teams",
    "excelonlinebusiness": "shared_excelonlinebusiness",
    "office365groups": "shared_office365groups",
}

SITE = "@parameters('taas_SiteUrl')"
WORKBOOK = "@parameters('taas_WorkbookPath')"
JOHN = "@parameters('taas_JohnUpn')"

# Site-relative path to the rubric files, including the document library.
# Live location (uploaded 2026-08-08):
#   https://netorgft20277289.sharepoint.com/sites/FlowGroup
#     /Shared Documents/TaaSFlow-Agents/Rubrics/
# If the rubrics later move to a dedicated TaaSFlow-Agents site with a
# top-level `Rubrics` library, this becomes "/Rubrics" and taas_SiteUrl
# changes — those two edits are the whole migration.
RUBRIC_ROOT = "/Shared Documents/TaaSFlow-Agents/Rubrics"

# Placeholders you replace in the designer (or with sed before packing).
# They are deliberately loud so a half-configured flow is obvious.
PH_DRIVE = "REPLACE_DRIVE_ID"
PH_TEAM = "REPLACE_TEAM_ID"
PH_CHANNEL = "REPLACE_CHANNEL_ID"


def api_conn(conn, operation_id, parameters, name):
    return {
        "type": "OpenApiConnection",
        "inputs": {
            "host": {
                "connectionName": conn,
                "operationId": operation_id,
                "apiId": "/providers/Microsoft.PowerApps/apis/" + conn,
            },
            "parameters": parameters,
            "authentication": "@parameters('$authentication')",
        },
        "metadata": meta(name),
    }


def spo_get_items(name, list_name, filter_query=None, top=None):
    p = {"dataset": SITE, "table": list_name}
    if filter_query:
        p["$filter"] = filter_query
    if top:
        p["$top"] = top
    return api_conn(APIS["sharepointonline"], "GetItems", p, name)


def spo_create(name, list_name, item):
    return api_conn(
        APIS["sharepointonline"],
        "PostItem",
        {"dataset": SITE, "table": list_name, "item": item},
        name,
    )


def spo_update(name, list_name, item_id, item):
    return api_conn(
        APIS["sharepointonline"],
        "PatchItem",
        {"dataset": SITE, "table": list_name, "id": item_id, "item": item},
        name,
    )


def spo_file(name, rubric):
    """Read a rubric. `rubric` is a bare filename, e.g. 'raid-updater.txt'."""
    return api_conn(
        APIS["sharepointonline"],
        "GetFileContentByPath",
        {
            "dataset": SITE,
            "path": "%s/%s" % (RUBRIC_ROOT, rubric),
            "inferContentType": True,
        },
        name,
    )


def excel_list(name, table):
    a = api_conn(
        APIS["excelonlinebusiness"],
        "GetItems",
        {
            "source": "me",
            "drive": PH_DRIVE,
            "file": WORKBOOK,
            "table": table,
            "dateTimeFormat": "ISO 8601",
        },
        name,
    )
    # Pagination on, 5000. The default 256-row truncation is silent and it is
    # the single most common cause of duplicate rows across this fleet.
    a["runtimeConfiguration"] = {"paginationPolicy": {"minimumItemCount": 5000}}
    return a


def excel_add(name, table, item):
    return api_conn(
        APIS["excelonlinebusiness"],
        "PostItem",
        {
            "source": "me",
            "drive": PH_DRIVE,
            "file": WORKBOOK,
            "table": table,
            "item": item,
        },
        name,
    )


def excel_update(name, table, key_column, key_value, item):
    return api_conn(
        APIS["excelonlinebusiness"],
        "PatchItem",
        {
            "source": "me",
            "drive": PH_DRIVE,
            "file": WORKBOOK,
            "table": table,
            "idColumn": key_column,
            "id": key_value,
            "item": item,
        },
        name,
    )


def teams_dm(name, upn, message):
    return api_conn(
        APIS["teams"],
        "PostMessageToConversation",
        {
            "poster": "Flow bot",
            "location": "Chat with Flow bot",
            "body/recipient": upn,
            "body/messageBody": message,
        },
        name,
    )


def teams_channel(name, message):
    return api_conn(
        APIS["teams"],
        "PostMessageToConversation",
        {
            "poster": "Flow bot",
            "location": "Channel",
            "body/recipient/groupId": PH_TEAM,
            "body/recipient/channelId": PH_CHANNEL,
            "body/messageBody": message,
        },
        name,
    )


def outlook_mail(name, folder, filter_query=None, top=50, search_query=None):
    p = {
        "folderPath": folder,
        "fetchOnlyUnread": False,
        "includeAttachments": False,
        "importance": "Any",
        "top": top,
    }
    if filter_query:
        p["$filter"] = filter_query
    if search_query:
        # Outlook search syntax, matches the address in any header — which is
        # what a thread needs. A $filter on `from` would drop our own replies.
        p["searchQuery"] = search_query
    return api_conn(APIS["office365"], "GetEmailsV3", p, name)


def graph(name, method, uri, body=None, connector="office365groups"):
    p = {"Uri": uri, "Method": method}
    if body is not None:
        p["Body"] = body
        p["ContentType"] = "application/json"
    return api_conn(APIS[connector], "HttpRequest", p, name)


# --------------------------------------------------------------------------
# Generic action helpers
# --------------------------------------------------------------------------


def compose(name, inputs):
    return {"type": "Compose", "inputs": inputs, "metadata": meta(name)}


def init_var(name, var_name, var_type, value):
    return {
        "type": "InitializeVariable",
        "inputs": {"variables": [{"name": var_name, "type": var_type, "value": value}]},
        "metadata": meta(name),
    }


def set_var(name, var_name, value):
    return {
        "type": "SetVariable",
        "inputs": {"name": var_name, "value": value},
        "metadata": meta(name),
    }


def append_var(name, var_name, value):
    return {
        "type": "AppendToArrayVariable",
        "inputs": {"name": var_name, "value": value},
        "metadata": meta(name),
    }


def query(name, from_expr, where_expr):
    return {
        "type": "Query",
        "inputs": {"from": from_expr, "where": where_expr},
        "metadata": meta(name),
    }


def select(name, from_expr, mapping):
    return {
        "type": "Select",
        "inputs": {"from": from_expr, "select": mapping},
        "metadata": meta(name),
    }


def parse_json(name, content, schema):
    return {
        "type": "ParseJson",
        "inputs": {"content": content, "schema": schema},
        "metadata": meta(name),
    }


def scope(name, actions):
    return {"type": "Scope", "actions": actions, "metadata": meta(name)}


def condition(name, expression, actions, else_actions=None):
    a = {
        "type": "If",
        "expression": expression,
        "actions": actions,
        "metadata": meta(name),
    }
    if else_actions is not None:
        a["else"] = {"actions": else_actions}
    return a


def foreach(name, from_expr, actions, concurrency=1):
    a = {
        "type": "Foreach",
        "foreach": from_expr,
        "actions": actions,
        "metadata": meta(name),
    }
    if concurrency:
        a["runtimeConfiguration"] = {"concurrency": {"repetitions": concurrency}}
    return a


def terminate(name, status="Failed"):
    return {
        "type": "Terminate",
        "inputs": {"runStatus": status},
        "metadata": meta(name),
    }


def after(action, deps):
    """Attach runAfter. deps = {"ActionName": ["Succeeded"]}"""
    action["runAfter"] = deps
    return action


# --------------------------------------------------------------------------
# The Claude call (F3)
# --------------------------------------------------------------------------

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "stop_reason": {"type": "string"},
        "content": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string"},
                    "text": {"type": "string"},
                },
            },
        },
        "usage": {
            "type": "object",
            "properties": {
                "input_tokens": {"type": "integer"},
                "output_tokens": {"type": "integer"},
            },
        },
    },
}


def claude_call(name, system_expr, user_expr, model="claude-sonnet-5", max_tokens=4000):
    a = {
        "type": "Http",
        "inputs": {
            "method": "POST",
            "uri": "https://api.anthropic.com/v1/messages",
            "headers": {
                "x-api-key": "@parameters('taas_AnthropicKey')",
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            "body": {
                "model": model,
                "max_tokens": max_tokens,
                "system": system_expr,
                "messages": [{"role": "user", "content": user_expr}],
            },
        },
        "metadata": meta(name),
        # Slow is not the same as failed. Without an explicit timeout the
        # default policy re-POSTs a request that is merely taking its time,
        # and you are billed for both.
        "limit": {"timeout": "PT5M"},
        "runtimeConfiguration": {
            "staticResult": {"staticResultOptions": "Disabled"}
        },
        "operationOptions": "DisableAsyncPattern",
    }
    a["inputs"]["retryPolicy"] = {
        "type": "exponential",
        "count": 3,
        "interval": "PT10S",
    }
    return a


def truncation_guard(parse_name, bot, log_actions_name="Log_truncated"):
    """stop_reason != end_turn means content[0].text is cut mid-JSON.
    Parse JSON then fails with an error that says nothing about truncation."""
    return condition(
        "Check_complete",
        {
            "equals": [
                "@body('%s')?['stop_reason']" % parse_name,
                "end_turn",
            ]
        },
        actions={},
        else_actions={
            log_actions_name: spo_create(
                log_actions_name,
                "AgentLog",
                {
                    "Title": bot,
                    "RunAt": "@{utcNow()}",
                    "Status": "failed",
                    "Summary": "@{concat('truncated response: ', coalesce(body('%s')?['stop_reason'], 'unknown'))}"
                    % parse_name,
                },
            ),
            "Terminate_truncated": after(
                terminate("Terminate_truncated", "Failed"),
                {log_actions_name: ["Succeeded"]},
            ),
        },
    )


# --------------------------------------------------------------------------
# F4 error handling — Try / Catch / Terminate
# --------------------------------------------------------------------------


def wrap_try_catch(bot, flow_name, try_actions):
    """Returns the full actions dict: Try scope, Catch scope, Terminate."""
    catch = scope(
        "Catch",
        {
            "Notify_failure": teams_dm(
                "Notify_failure",
                JOHN,
                "@{concat('⚠️ ', '%s', ' failed\n', string(result('Try')[0]?['error']?['message']))}"
                % flow_name,
            ),
            "Log_failure": after(
                spo_create(
                    "Log_failure",
                    "AgentLog",
                    {
                        "Title": bot,
                        "RunAt": "@{utcNow()}",
                        "Status": "failed",
                        "Summary": "@{substring(string(result('Try')), 0, min(3000, length(string(result('Try')))))}",
                    },
                ),
                {"Notify_failure": ["Succeeded"]},
            ),
        },
    )
    catch["runAfter"] = {"Try": ["Failed", "TimedOut"]}

    # Without this the run reports Succeeded and the failure never surfaces
    # in the run history.
    term = terminate("Terminate_failed", "Failed")
    term["runAfter"] = {"Catch": ["Succeeded"]}

    return {
        "Try": scope("Try", try_actions),
        "Catch": catch,
        "Terminate_failed": term,
    }


# --------------------------------------------------------------------------
# Definition envelope
# --------------------------------------------------------------------------

PARAMS = {
    "taas_AnthropicKey": {
        "type": "String",
        "metadata": {"schemaName": "taas_AnthropicKey"},
        "description": "Anthropic API key (environment variable)",
        "defaultValue": "",
    },
    "taas_AttioKey": {
        "type": "String",
        "metadata": {"schemaName": "taas_AttioKey"},
        "description": "Attio API key (environment variable)",
        "defaultValue": "",
    },
    "taas_WorkbookPath": {
        "type": "String",
        "metadata": {"schemaName": "taas_WorkbookPath"},
        "description": "Path to the RAID workbook",
        "defaultValue": "",
    },
    "taas_SiteUrl": {
        "type": "String",
        "metadata": {"schemaName": "taas_SiteUrl"},
        "description": "TaaSFlow-Agents SharePoint site URL",
        "defaultValue": "",
    },
    "taas_JohnUpn": {
        "type": "String",
        "metadata": {"schemaName": "taas_JohnUpn"},
        "description": "John's UPN for Teams DMs",
        "defaultValue": "",
    },
}


def definition(trigger, actions, used_params=None):
    d = {
        "$schema": "https://schema.management.azure.com/providers/Microsoft.Logic/schemas/2016-06-01/workflowdefinition.json#",
        "contentVersion": "1.0.0.0",
        "parameters": {
            "$connections": {"defaultValue": {}, "type": "Object"},
            "$authentication": {"defaultValue": {}, "type": "SecureObject"},
        },
        "triggers": trigger,
        "actions": actions,
        "outputs": {},
    }
    for k in used_params or []:
        d["parameters"][k] = PARAMS[k]
    return d


def conn_refs(conns):
    return {
        c: {"runtimeSource": "embedded", "connection": {}, "api": {"name": c}}
        for c in conns
    }


def recurrence(frequency, interval, schedule=None, timezone=TZ):
    r = {"frequency": frequency, "interval": interval}
    if timezone:
        r["timeZone"] = timezone
    if schedule:
        r["schedule"] = schedule
    return {"Recurrence": {"type": "Recurrence", "recurrence": r, "metadata": meta("trigger")}}


def manual_trigger(fields=None):
    """Button trigger with text inputs.

    Power Automate names button inputs text, text_1, text_2 ... regardless of
    their display label, and that is how triggerBody() addresses them. The
    label lives in `title`.
    """
    props = {}
    required = []
    for i, f in enumerate(fields or []):
        key = "text" if i == 0 else "text_%d" % i
        props[key] = {"title": f, "type": "string", "x-ms-dynamically-added": True}
        required.append(key)
    return {
        "manual": {
            "type": "Request",
            "kind": "Button",
            "inputs": {
                "schema": {
                    "type": "object",
                    "properties": props,
                    "required": required,
                }
            },
            "metadata": meta("manual"),
        }
    }


def log_ok(bot, summary, name="Log_ok"):
    return spo_create(
        name,
        "AgentLog",
        {
            "Title": bot,
            "RunAt": "@{utcNow()}",
            "Status": "ok",
            "Summary": summary,
        },
    )


def numbered_lines(name, array_expr, item_field="item", reason_field="reason"):
    """A numbered '1. thing (why)' list.

    Power Automate's indexOf() takes strings, not arrays, so there is no way
    to get a position inside a Select over the array itself. Select over
    range() and index back into the array instead.
    """
    return select(
        name,
        "@range(0, length(%s))" % array_expr,
        "@concat(string(add(item(), 1)), '. ', coalesce({arr}[item()]?['{f}'], ''), '  (', coalesce({arr}[item()]?['{r}'], ''), ')')".format(
            arr=array_expr, f=item_field, r=reason_field
        ),
    )


# ==========================================================================
# BOT-01 · RAID Updater
# ==========================================================================

ADD_SCHEMA = {
    "type": "object",
    "properties": {
        "add": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "table": {"type": "string"},
                    "client": {"type": "string"},
                    "item": {"type": "string"},
                    "owner": {"type": "string"},
                    "due": {"type": "string"},
                    "priority": {"type": "string"},
                    "source": {"type": "string"},
                },
                # Only table+item. Requiring owner or due would fail parsing on
                # exactly the rows the rubric is designed to emit with blanks.
                "required": ["table", "item"],
            },
        },
        # A queue entry is a complete row plus a reason: `commit 1,3` writes
        # it verbatim, with no second pass to fill in a blank.
        "queue": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                    "table": {"type": "string"},
                    "client": {"type": "string"},
                    "item": {"type": "string"},
                    "owner": {"type": "string"},
                    "due": {"type": "string"},
                    "priority": {"type": "string"},
                    "source": {"type": "string"},
                },
            },
        },
    },
}

MAIL_SHAPE = {
    "From": "@item()?['from']",
    "Subject": "@item()?['subject']",
    "Received": "@item()?['receivedDateTime']",
    "Preview": "@substring(coalesce(item()?['bodyPreview'],''), 0, min(600, length(coalesce(item()?['bodyPreview'],''))))",
}


def bot01():
    add_row_item = {
        "RowID": "@{guid()}",
        "Client": "@{items('For_each_add')?['client']}",
        "Item": "@{items('For_each_add')?['item']}",
        "Owner": "@{items('For_each_add')?['owner']}",
        "Due": "@{items('For_each_add')?['due']}",
        "Priority": "@{items('For_each_add')?['priority']}",
        "Status": "Open",
        "Source": "@{items('For_each_add')?['source']}",
        "AddedBy": "raid-updater",
        "AddedAt": "@{utcNow()}",
    }

    write_scope = scope(
        "Try_write",
        {
            "Switch_table": {
                "type": "Switch",
                "expression": "@items('For_each_add')?['table']",
                "cases": {
                    "Workplan": {
                        "case": "tblWorkplan",
                        "actions": {
                            "Add_workplan": excel_add(
                                "Add_workplan", "tblWorkplan", add_row_item
                            )
                        },
                    },
                    "WeeklyRAID": {
                        "case": "tblWeeklyRAID",
                        "actions": {
                            "Add_weekly": excel_add(
                                "Add_weekly", "tblWeeklyRAID", add_row_item
                            )
                        },
                    },
                    "CRM": {
                        "case": "tblCRM",
                        "actions": {
                            "Add_crm": excel_add("Add_crm", "tblCRM", add_row_item)
                        },
                    },
                },
                "default": {"actions": {}},
                "metadata": meta("Switch_table"),
            }
        },
    )

    # 423-lock survival: a locked workbook parks the row instead of losing
    # the whole run's extraction.
    catch_write = after(
        append_var("Park_pending", "PendingWrites", "@items('For_each_add')"),
        {"Try_write": ["Failed", "TimedOut"]},
    )

    seen_ok = after(
        {
            "type": "AppendToStringVariable",
            "inputs": {"name": "SeenHashes", "value": "@{outputs('Hash')}|"},
            "metadata": meta("Remember_hash"),
        },
        {"Try_write": ["Succeeded"]},
    )

    for_each_add = foreach(
        "For_each_add",
        "@body('Parse_result')?['add']",
        {
            "Hash": compose(
                "Hash",
                "@{toLower(concat(coalesce(items('For_each_add')?['client'],''), '|', coalesce(items('For_each_add')?['item'],'')))}",
            ),
            "If_new": after(
                condition(
                    "If_new",
                    {"not": {"contains": ["@variables('SeenHashes')", "@outputs('Hash')"]}},
                    actions={
                        "Try_write": write_scope,
                        "Catch_write": catch_write,
                        "Remember_hash": seen_ok,
                    },
                ),
                {"Hash": ["Succeeded"]},
            ),
        },
        concurrency=1,
    )

    try_actions = {
        # 1 · state
        "Get_cursor": spo_get_items(
            "Get_cursor", "AgentState", "Title eq 'raid-updater-cursor'", 1
        ),
        "Init_Cursor": after(
            init_var(
                "Init_Cursor",
                "Cursor",
                "string",
                "@{coalesce(first(body('Get_cursor')?['value'])?['Value'], addHours(utcNow(), -2))}",
            ),
            {"Get_cursor": ["Succeeded"]},
        ),
        "Get_hashes": after(
            spo_get_items(
                "Get_hashes", "AgentState", "Title eq 'raid-updater-seen-hashes'", 1
            ),
            {"Init_Cursor": ["Succeeded"]},
        ),
        "Init_SeenHashes": after(
            init_var(
                "Init_SeenHashes",
                "SeenHashes",
                "string",
                "@{coalesce(first(body('Get_hashes')?['value'])?['Value'], '')}",
            ),
            {"Get_hashes": ["Succeeded"]},
        ),
        "Init_PendingWrites": after(
            init_var("Init_PendingWrites", "PendingWrites", "array", []),
            {"Init_SeenHashes": ["Succeeded"]},
        ),
        "Init_TeamsMessages": after(
            init_var("Init_TeamsMessages", "TeamsMessages", "array", []),
            {"Init_PendingWrites": ["Succeeded"]},
        ),
        # 2 · mail
        "Get_inbox": after(
            outlook_mail(
                "Get_inbox", "Inbox", "receivedDateTime ge @{variables('Cursor')}"
            ),
            {"Init_TeamsMessages": ["Succeeded"]},
        ),
        "Get_sent": after(
            outlook_mail(
                "Get_sent", "Sent Items", "receivedDateTime ge @{variables('Cursor')}"
            ),
            {"Get_inbox": ["Succeeded"]},
        ),
        "Shape_inbox": after(
            select("Shape_inbox", "@body('Get_inbox')?['value']", MAIL_SHAPE),
            {"Get_sent": ["Succeeded"]},
        ),
        "Shape_sent": after(
            select("Shape_sent", "@body('Get_sent')?['value']", MAIL_SHAPE),
            {"Shape_inbox": ["Succeeded"]},
        ),
        # 3 · Teams channel messages
        "Get_channel_messages": after(
            api_conn(
                APIS["teams"],
                "GetMessages",
                {"groupId": PH_TEAM, "channelId": PH_CHANNEL},
                "Get_channel_messages",
            ),
            {"Shape_sent": ["Succeeded"]},
        ),
        "Filter_channel": after(
            query(
                "Filter_channel",
                "@coalesce(body('Get_channel_messages')?['value'], json('[]'))",
                "@greater(item()?['createdDateTime'], variables('Cursor'))",
            ),
            {"Get_channel_messages": ["Succeeded"]},
        ),
        # 4 · Attio
        "Get_attio_notes": after(
            {
                "type": "Http",
                "inputs": {
                    "method": "GET",
                    "uri": "https://api.attio.com/v2/notes?limit=50",
                    "headers": {
                        "Authorization": "Bearer @{parameters('taas_AttioKey')}"
                    },
                    "retryPolicy": {
                        "type": "exponential",
                        "count": 2,
                        "interval": "PT10S",
                    },
                },
                "metadata": meta("Get_attio_notes"),
            },
            {"Filter_channel": ["Succeeded"]},
        ),
        "Filter_attio": after(
            query(
                "Filter_attio",
                "@coalesce(body('Get_attio_notes')?['data'], json('[]'))",
                "@greater(item()?['created_at'], variables('Cursor'))",
            ),
            {"Get_attio_notes": ["Succeeded", "Failed"]},
        ),
        # 5 · current RAID
        "List_workplan": after(
            excel_list("List_workplan", "tblWorkplan"), {"Filter_attio": ["Succeeded"]}
        ),
        "List_weekly": after(
            excel_list("List_weekly", "tblWeeklyRAID"), {"List_workplan": ["Succeeded"]}
        ),
        "List_crm": after(
            excel_list("List_crm", "tblCRM"), {"List_weekly": ["Succeeded"]}
        ),
        # 6 · bundle
        "Init_InputBundle": after(
            init_var(
                "Init_InputBundle",
                "InputBundle",
                "object",
                {
                    "cursor": "@{variables('Cursor')}",
                    "email": "@take(body('Shape_inbox'), 100)",
                    "sent": "@take(body('Shape_sent'), 100)",
                    "teams": "@take(body('Filter_channel'), 100)",
                    "attio_notes": "@take(body('Filter_attio'), 100)",
                    "raid": {
                        "tblWorkplan": "@body('List_workplan')?['value']",
                        "tblWeeklyRAID": "@body('List_weekly')?['value']",
                        "tblCRM": "@body('List_crm')?['value']",
                    },
                },
            ),
            {"List_crm": ["Succeeded"]},
        ),
        # 7 · Claude
        "Get_rubric": after(
            spo_file("Get_rubric", "raid-updater.txt"),
            {"Init_InputBundle": ["Succeeded"]},
        ),
        "Claude": after(
            claude_call(
                "Claude",
                "@{body('Get_rubric')}",
                "@{string(variables('InputBundle'))}",
            ),
            {"Get_rubric": ["Succeeded"]},
        ),
        "Parse_response": after(
            parse_json("Parse_response", "@body('Claude')", RESPONSE_SCHEMA),
            {"Claude": ["Succeeded"]},
        ),
        "Check_complete": after(
            truncation_guard("Parse_response", "BOT-01"),
            {"Parse_response": ["Succeeded"]},
        ),
        "Parse_result": after(
            parse_json(
                "Parse_result",
                "@body('Parse_response')?['content'][0]['text']",
                ADD_SCHEMA,
            ),
            {"Check_complete": ["Succeeded"]},
        ),
        # 8 · write
        "Retry_pending": after(
            foreach(
                "Retry_pending",
                "@json(coalesce(first(body('Get_pending')?['value'])?['Value'], '[]'))",
                {
                    "Add_pending_row": excel_add(
                        "Add_pending_row",
                        "tblWorkplan",
                        {
                            "RowID": "@{guid()}",
                            "Client": "@{items('Retry_pending')?['client']}",
                            "Item": "@{items('Retry_pending')?['item']}",
                            "Owner": "@{items('Retry_pending')?['owner']}",
                            "Due": "@{items('Retry_pending')?['due']}",
                            "Priority": "@{items('Retry_pending')?['priority']}",
                            "Status": "Open",
                            "AddedBy": "raid-updater-retry",
                            "AddedAt": "@{utcNow()}",
                        },
                    )
                },
                concurrency=1,
            ),
            {"Get_pending": ["Succeeded"]},
        ),
        "Get_pending": after(
            spo_get_items(
                "Get_pending", "AgentState", "Title eq 'raid-updater-pending-writes'", 1
            ),
            {"Parse_result": ["Succeeded"]},
        ),
        "If_has_adds": after(
            condition(
                "If_has_adds",
                {"greater": ["@length(body('Parse_result')?['add'])", 0]},
                actions={"For_each_add": for_each_add},
            ),
            {"Retry_pending": ["Succeeded"]},
        ),
        # 9 · digest
        "Build_queue_lines": after(
            numbered_lines("Build_queue_lines", "body('Parse_result')?['queue']"),
            {"If_has_adds": ["Succeeded"]},
        ),
        "Build_add_lines": after(
            select(
                "Build_add_lines",
                "@body('Parse_result')?['add']",
                "@concat('• ', coalesce(item()?['client'],''), ' — ', coalesce(item()?['item'],''))",
            ),
            {"Build_queue_lines": ["Succeeded"]},
        ),
        "Post_digest": after(
            teams_dm(
                "Post_digest",
                JOHN,
                "@{concat('RAID Updater · ', convertFromUtc(utcNow(), '"
                + TZ
                + "', 'HH:mm'), '\n\nAdded ', string(length(body('Parse_result')?['add'])), ':\n', join(body('Build_add_lines'), '\n'), '\n\nNeeds you:\n', join(body('Build_queue_lines'), '\n'), '\n\nreply: commit 1,3')}",
            ),
            {"Build_add_lines": ["Succeeded"]},
        ),
        # 10 · persist state
        "Save_queue": after(
            spo_update(
                "Save_queue",
                "AgentState",
                "@{first(body('Get_queue')?['value'])?['ID']}",
                {
                    "Title": "raid-updater-queue",
                    "Value": "@{string(body('Parse_result')?['queue'])}",
                },
            ),
            {"Get_queue": ["Succeeded"]},
        ),
        "Get_queue": after(
            spo_get_items(
                "Get_queue", "AgentState", "Title eq 'raid-updater-queue'", 1
            ),
            {"Post_digest": ["Succeeded"]},
        ),
        "Save_hashes": after(
            spo_update(
                "Save_hashes",
                "AgentState",
                "@{first(body('Get_hashes')?['value'])?['ID']}",
                {
                    "Title": "raid-updater-seen-hashes",
                    # Keep the tail only. This string is read into memory every
                    # run and grows forever otherwise; older items are still
                    # visible to the rubric via the workbook itself.
                    "Value": "@{substring(variables('SeenHashes'), max(0, sub(length(variables('SeenHashes')), 20000)), min(20000, length(variables('SeenHashes'))))}",
                },
            ),
            {"Save_queue": ["Succeeded"]},
        ),
        "Save_pending": after(
            spo_update(
                "Save_pending",
                "AgentState",
                "@{first(body('Get_pending')?['value'])?['ID']}",
                {
                    "Title": "raid-updater-pending-writes",
                    "Value": "@{string(variables('PendingWrites'))}",
                },
            ),
            {"Save_hashes": ["Succeeded"]},
        ),
        # Cursor advances only on the success path. A failed run that moves it
        # loses two hours of communication permanently.
        "Save_cursor": after(
            spo_update(
                "Save_cursor",
                "AgentState",
                "@{first(body('Get_cursor')?['value'])?['ID']}",
                {"Title": "raid-updater-cursor", "Value": "@{utcNow()}"},
            ),
            {"Save_pending": ["Succeeded"]},
        ),
        "Log_ok": after(
            log_ok(
                "BOT-01",
                "@{concat('added ', string(length(body('Parse_result')?['add'])), ', queued ', string(length(body('Parse_result')?['queue'])), ', parked ', string(length(variables('PendingWrites'))))}",
            ),
            {"Save_cursor": ["Succeeded"]},
        ),
    }

    return {
        "name": "BOT-01 RAID Updater",
        "conns": [
            APIS["sharepointonline"],
            APIS["office365"],
            APIS["teams"],
            APIS["excelonlinebusiness"],
        ],
        "params": [
            "taas_AnthropicKey",
            "taas_AttioKey",
            "taas_WorkbookPath",
            "taas_SiteUrl",
            "taas_JohnUpn",
        ],
        "trigger": recurrence(
            "Hour",
            2,
            {
                "hours": ["8", "10", "12", "14", "16", "18"],
                "minutes": [0],
                "weekDays": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
            },
        ),
        "actions": wrap_try_catch("BOT-01", "BOT-01 RAID Updater", try_actions),
    }


# ==========================================================================
# BOT-02 · Command Center Brief
# ==========================================================================


def bot02():
    day_start = "@{concat(convertFromUtc(utcNow(), '%s', 'yyyy-MM-dd'), 'T00:00:00')}" % TZ
    day_end = "@{concat(convertFromUtc(utcNow(), '%s', 'yyyy-MM-dd'), 'T23:59:59')}" % TZ

    try_actions = {
        # Monday reaches back to Friday 18:00 — Friday-evening client mail is
        # three days stale by Monday morning otherwise.
        "Init_Since": init_var(
            "Init_Since",
            "Since",
            "string",
            "@{concat(convertFromUtc(addDays(utcNow(), if(equals(dayOfWeek(utcNow()), 1), -3, -1)), '%s', 'yyyy-MM-dd'), 'T18:00:00')}"
            % TZ,
        ),
        "Get_calendar": after(
            api_conn(
                APIS["office365"],
                "GetEventsCalendarViewV3",
                # Calendar *view*, not Get events: it expands recurring
                # meetings into today's real instances. Get events returns the
                # recurrence master and the brief lists a standup that was
                # cancelled in March.
                {
                    "calendarId": "Calendar",
                    "startDateTimeUtc": day_start,
                    "endDateTimeUtc": day_end,
                },
                "Get_calendar",
            ),
            {"Init_Since": ["Succeeded"]},
        ),
        "Shape_calendar": after(
            select(
                "Shape_calendar",
                "@body('Get_calendar')?['value']",
                {
                    "Subject": "@item()?['subject']",
                    "Start": "@item()?['start']",
                    "End": "@item()?['end']",
                    "Location": "@item()?['location']",
                },
            ),
            {"Get_calendar": ["Succeeded"]},
        ),
        "Get_mail": after(
            outlook_mail(
                "Get_mail", "Inbox", "receivedDateTime ge @{variables('Since')}"
            ),
            {"Shape_calendar": ["Succeeded"]},
        ),
        "Filter_mail": after(
            query(
                "Filter_mail",
                "@body('Get_mail')?['value']",
                "@or(equals(item()?['isRead'], false), equals(item()?['flag']?['flagStatus'], 'flagged'))",
            ),
            {"Get_mail": ["Succeeded"]},
        ),
        "Shape_mail": after(
            select(
                "Shape_mail",
                "@body('Filter_mail')",
                dict(MAIL_SHAPE, IsRead="@item()?['isRead']"),
            ),
            {"Filter_mail": ["Succeeded"]},
        ),
        "Get_chats": after(
            graph(
                "Get_chats",
                "GET",
                "https://graph.microsoft.com/v1.0/me/chats?$expand=lastMessagePreview",
            ),
            {"Shape_mail": ["Succeeded"]},
        ),
        "Filter_chats": after(
            query(
                "Filter_chats",
                "@coalesce(body('Get_chats')?['value'], json('[]'))",
                "@greater(coalesce(item()?['lastMessagePreview']?['createdDateTime'], '1970-01-01'), variables('Since'))",
            ),
            {"Get_chats": ["Succeeded", "Failed"]},
        ),
        "Shape_chats": after(
            select(
                "Shape_chats",
                "@body('Filter_chats')",
                {
                    "Chat": "@coalesce(item()?['topic'], item()?['id'])",
                    "CreatedAt": "@item()?['lastMessagePreview']?['createdDateTime']",
                    "Text": "@item()?['lastMessagePreview']?['body']?['content']",
                },
            ),
            {"Filter_chats": ["Succeeded"]},
        ),
        "Get_attio_tasks": after(
            {
                "type": "Http",
                "inputs": {
                    "method": "GET",
                    "uri": "https://api.attio.com/v2/tasks?limit=50",
                    "headers": {
                        "Authorization": "Bearer @{parameters('taas_AttioKey')}"
                    },
                    "retryPolicy": {
                        "type": "exponential",
                        "count": 2,
                        "interval": "PT10S",
                    },
                },
                "metadata": meta("Get_attio_tasks"),
            },
            {"Shape_chats": ["Succeeded"]},
        ),
        "Filter_attio_tasks": after(
            query(
                "Filter_attio_tasks",
                "@coalesce(body('Get_attio_tasks')?['data'], json('[]'))",
                "@and(equals(item()?['is_completed'], false), lessOrEquals(coalesce(item()?['deadline_at'], '9999'), utcNow()))",
            ),
            {"Get_attio_tasks": ["Succeeded", "Failed"]},
        ),
        # The ingredient that makes this a diff against the plan rather than a
        # worse version of Outlook's own daily digest.
        "List_workplan": after(
            excel_list("List_workplan", "tblWorkplan"),
            {"Filter_attio_tasks": ["Succeeded"]},
        ),
        "List_weekly": after(
            excel_list("List_weekly", "tblWeeklyRAID"), {"List_workplan": ["Succeeded"]}
        ),
        "List_crm": after(
            excel_list("List_crm", "tblCRM"), {"List_weekly": ["Succeeded"]}
        ),
        "Init_InputBundle": after(
            init_var(
                "Init_InputBundle",
                "InputBundle",
                "object",
                {
                    "now": "@{convertFromUtc(utcNow(), '%s', 'yyyy-MM-dd HH:mm')}" % TZ,
                    "calendar": "@body('Shape_calendar')",
                    "email": "@take(body('Shape_mail'), 60)",
                    "teams": "@take(body('Shape_chats'), 60)",
                    "attio": "@body('Filter_attio_tasks')",
                    "raid": {
                        "tblWorkplan": "@body('List_workplan')?['value']",
                        "tblWeeklyRAID": "@body('List_weekly')?['value']",
                        "tblCRM": "@body('List_crm')?['value']",
                    },
                },
            ),
            {"List_crm": ["Succeeded"]},
        ),
        "Get_rubric": after(
            spo_file("Get_rubric", "command-center.txt"),
            {"Init_InputBundle": ["Succeeded"]},
        ),
        "Claude": after(
            claude_call(
                "Claude",
                "@{body('Get_rubric')}",
                "@{string(variables('InputBundle'))}",
                model="claude-opus-5",
                max_tokens=1500,
            ),
            {"Get_rubric": ["Succeeded"]},
        ),
        "Parse_response": after(
            parse_json("Parse_response", "@body('Claude')", RESPONSE_SCHEMA),
            {"Claude": ["Succeeded"]},
        ),
        # Output is prose in a fixed skeleton — no second Parse JSON, and
        # nothing wrapped around it. The rubric already produced the exact
        # intended shape.
        "Post_brief": after(
            teams_dm(
                "Post_brief",
                JOHN,
                "@{body('Parse_response')?['content'][0]['text']}",
            ),
            {"Parse_response": ["Succeeded"]},
        ),
        "Log_ok": after(
            log_ok(
                "BOT-02",
                "@{substring(body('Parse_response')?['content'][0]['text'], 0, min(200, length(body('Parse_response')?['content'][0]['text'])))}",
            ),
            {"Post_brief": ["Succeeded"]},
        ),
    }

    return {
        "name": "BOT-02 Command Center Brief",
        "conns": [
            APIS["sharepointonline"],
            APIS["office365"],
            APIS["teams"],
            APIS["excelonlinebusiness"],
            APIS["office365groups"],
        ],
        "params": [
            "taas_AnthropicKey",
            "taas_AttioKey",
            "taas_WorkbookPath",
            "taas_SiteUrl",
            "taas_JohnUpn",
        ],
        "trigger": recurrence(
            "Week",
            1,
            {
                "hours": ["7"],
                "minutes": [30],
                "weekDays": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
            },
        ),
        "actions": wrap_try_catch(
            "BOT-02", "BOT-02 Command Center Brief", try_actions
        ),
    }


# ==========================================================================
# BOT-03 · Weekly RAID Review
# ==========================================================================

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "report": {"type": "string"},
        "dms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "owner": {"type": "string"},
                    "text": {"type": "string"},
                },
            },
        },
        "health": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "table": {"type": "string"},
                    "rowId": {"type": "string"},
                    "health": {"type": "string"},
                    "why": {"type": "string"},
                },
            },
        },
    },
}


def bot03():
    open_status = "equals(toLower(coalesce(item()?['Status'],'')), 'open')"

    review_actions = {
        "Get_rubric": spo_file("Get_rubric", "raid-review.txt"),
        "Init_InputBundle": after(
            init_var(
                "Init_InputBundle",
                "InputBundle",
                "object",
                {
                    "today": "@{outputs('Today')}",
                    "flagged": {
                        "no_owner": "@body('Filter_no_owner')",
                        "no_due": "@body('Filter_no_due')",
                        "overdue": "@body('Filter_overdue')",
                        "stale_touch": "@body('Filter_stale_touch')",
                    },
                    "counts_by_owner": {
                        "John": "@length(body('Count_john'))",
                        "Fabiana": "@length(body('Count_fabiana'))",
                        "Kaio": "@length(body('Count_kaio'))",
                        "unowned": "@length(body('Filter_no_owner'))",
                    },
                    "all_rows": {
                        "tblWorkplan": "@body('List_workplan')?['value']",
                        "tblWeeklyRAID": "@body('List_weekly')?['value']",
                        "tblCRM": "@body('List_crm')?['value']",
                    },
                },
            ),
            {"Get_rubric": ["Succeeded"]},
        ),
        "Claude": after(
            claude_call(
                "Claude",
                "@{body('Get_rubric')}",
                "@{string(variables('InputBundle'))}",
                max_tokens=3000,
            ),
            {"Init_InputBundle": ["Succeeded"]},
        ),
        "Parse_response": after(
            parse_json("Parse_response", "@body('Claude')", RESPONSE_SCHEMA),
            {"Claude": ["Succeeded"]},
        ),
        "Check_complete": after(
            truncation_guard("Parse_response", "BOT-03"),
            {"Parse_response": ["Succeeded"]},
        ),
        "Parse_review": after(
            parse_json(
                "Parse_review",
                "@body('Parse_response')?['content'][0]['text']",
                REVIEW_SCHEMA,
            ),
            {"Check_complete": ["Succeeded"]},
        ),
        "Post_report": after(
            teams_channel("Post_report", "@{body('Parse_review')?['report']}"),
            {"Parse_review": ["Succeeded"]},
        ),
        # Three people, one place, visible in the run history when a DM goes
        # missing. Replace the two placeholder addresses before first run.
        "OwnerMap": after(
            compose(
                "OwnerMap",
                {
                    "John": "@{parameters('taas_JohnUpn')}",
                    "Fabiana": "REPLACE_fabiana@taasflow.com",
                    "Kaio": "REPLACE_kaio@taasflow.com",
                },
            ),
            {"Post_report": ["Succeeded"]},
        ),
        "For_each_dm": after(
            foreach(
                "For_each_dm",
                "@body('Parse_review')?['dms']",
                {
                    "If_owner_known": condition(
                        "If_owner_known",
                        {
                            "not": {
                                "equals": [
                                    "@coalesce(outputs('OwnerMap')?[items('For_each_dm')?['owner']], '')",
                                    "",
                                ]
                            }
                        },
                        actions={
                            "Post_dm": teams_dm(
                                "Post_dm",
                                "@{outputs('OwnerMap')[items('For_each_dm')?['owner']]}",
                                "@{items('For_each_dm')?['text']}",
                            )
                        },
                    )
                },
                concurrency=1,
            ),
            {"OwnerMap": ["Succeeded"]},
        ),
        # A failed write-back must not cost you the report, which is the part
        # people actually read.
        "Try_health": after(
            scope(
                "Try_health",
                {
                    "For_each_health": foreach(
                        "For_each_health",
                        "@body('Parse_review')?['health']",
                        {
                            "Update_health": excel_update(
                                "Update_health",
                                "tblWorkplan",
                                "RowID",
                                "@{items('For_each_health')?['rowId']}",
                                {"Health": "@{items('For_each_health')?['health']}"},
                            )
                        },
                        concurrency=1,
                    )
                },
            ),
            {"For_each_dm": ["Succeeded"]},
        ),
        "Log_ok": after(
            log_ok(
                "BOT-03",
                "@{concat('overdue ', string(length(body('Filter_overdue'))), ' · unowned ', string(length(body('Filter_no_owner'))), ' · undated ', string(length(body('Filter_no_due'))), ' · stale ', string(length(body('Filter_stale_touch'))), ' · DMs ', string(length(body('Parse_review')?['dms'])))}",
            ),
            {"Try_health": ["Succeeded", "Failed"]},
        ),
    }

    try_actions = {
        "Today": compose(
            "Today", "@{convertFromUtc(utcNow(), '%s', 'yyyy-MM-dd')}" % TZ
        ),
        "List_workplan": after(
            excel_list("List_workplan", "tblWorkplan"), {"Today": ["Succeeded"]}
        ),
        "List_weekly": after(
            excel_list("List_weekly", "tblWeeklyRAID"), {"List_workplan": ["Succeeded"]}
        ),
        "List_crm": after(
            excel_list("List_crm", "tblCRM"), {"List_weekly": ["Succeeded"]}
        ),
        # Deterministic. Filtering rows has a right answer, and paying a model
        # to do it means paying for a chance of getting it wrong.
        "Filter_no_owner": after(
            query(
                "Filter_no_owner",
                "@body('List_workplan')?['value']",
                "@and(empty(trim(coalesce(item()?['Owner'], ''))), not(equals(toLower(coalesce(item()?['Status'],'')), 'done')))",
            ),
            {"List_crm": ["Succeeded"]},
        ),
        "Filter_no_due": after(
            query(
                "Filter_no_due",
                "@body('List_workplan')?['value']",
                "@and(empty(trim(coalesce(item()?['Due'], ''))), %s)" % open_status,
            ),
            {"Filter_no_owner": ["Succeeded"]},
        ),
        "Filter_overdue": after(
            query(
                "Filter_overdue",
                "@body('List_workplan')?['value']",
                "@and(not(empty(trim(coalesce(item()?['Due'], '')))), less(item()?['Due'], outputs('Today')), %s)"
                % open_status,
            ),
            {"Filter_no_due": ["Succeeded"]},
        ),
        "Filter_stale_touch": after(
            query(
                "Filter_stale_touch",
                "@body('List_crm')?['value']",
                "@and(not(empty(trim(coalesce(item()?['NextTouch'], '')))), less(item()?['NextTouch'], outputs('Today')), not(contains(createArray('closed','lost'), toLower(coalesce(item()?['Stage'],'')))))",
            ),
            {"Filter_overdue": ["Succeeded"]},
        ),
        "Count_john": after(
            query(
                "Count_john",
                "@body('List_workplan')?['value']",
                "@equals(toLower(coalesce(item()?['Owner'],'')), 'john')",
            ),
            {"Filter_stale_touch": ["Succeeded"]},
        ),
        "Count_fabiana": after(
            query(
                "Count_fabiana",
                "@body('List_workplan')?['value']",
                "@equals(toLower(coalesce(item()?['Owner'],'')), 'fabiana')",
            ),
            {"Count_john": ["Succeeded"]},
        ),
        "Count_kaio": after(
            query(
                "Count_kaio",
                "@body('List_workplan')?['value']",
                "@equals(toLower(coalesce(item()?['Owner'],'')), 'kaio')",
            ),
            {"Count_fabiana": ["Succeeded"]},
        ),
        # A clean week should cost nothing and should still produce a message.
        # Silence is indistinguishable from a broken flow.
        "If_anything_flagged": after(
            condition(
                "If_anything_flagged",
                {
                    "greater": [
                        "@add(add(length(body('Filter_no_owner')), length(body('Filter_no_due'))), add(length(body('Filter_overdue')), length(body('Filter_stale_touch'))))",
                        0,
                    ]
                },
                actions=review_actions,
                else_actions={
                    "Post_clean": teams_channel(
                        "Post_clean",
                        "RAID clean — nothing flagged this week.",
                    ),
                    "Log_clean": after(
                        log_ok("BOT-03", "clean — nothing flagged", name="Log_clean"),
                        {"Post_clean": ["Succeeded"]},
                    ),
                },
            ),
            {"Count_kaio": ["Succeeded"]},
        ),
    }

    return {
        "name": "BOT-03 Weekly RAID Review",
        "conns": [
            APIS["sharepointonline"],
            APIS["teams"],
            APIS["excelonlinebusiness"],
        ],
        "params": [
            "taas_AnthropicKey",
            "taas_WorkbookPath",
            "taas_SiteUrl",
            "taas_JohnUpn",
        ],
        "trigger": recurrence(
            "Week", 1, {"hours": ["8"], "minutes": [0], "weekDays": ["Monday"]}
        ),
        "actions": wrap_try_catch("BOT-03", "BOT-03 Weekly RAID Review", try_actions),
    }


# ==========================================================================
# BOT-04 · CRM Follow-Up  (drafts only — no send action anywhere)
# ==========================================================================

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string"},
        "body": {"type": "string"},
        "in_reply_to": {"type": "string"},
        "rationale": {"type": "string"},
        "skip": {"type": "string"},
    },
    # No "required": the rubric returns either a draft or {"skip": "..."},
    # and a required list makes one of the two shapes fail to parse.
}


def bot04():
    contact_email = "@{items('For_each_contact')?['Email']}"
    per_contact = {
        "Get_thread_in": outlook_mail(
            "Get_thread_in", "Inbox", top=10, search_query=contact_email
        ),
        "Get_thread_out": after(
            outlook_mail(
                "Get_thread_out", "Sent Items", top=10, search_query=contact_email
            ),
            {"Get_thread_in": ["Succeeded"]},
        ),
        "Shape_thread": after(
            select(
                "Shape_thread",
                "@union(coalesce(body('Get_thread_in')?['value'], json('[]')), coalesce(body('Get_thread_out')?['value'], json('[]')))",
                {
                    "Subject": "@item()?['subject']",
                    "From": "@item()?['from']",
                    "To": "@item()?['toRecipients']",
                    "Date": "@item()?['receivedDateTime']",
                    "MessageId": "@item()?['id']",
                    "Body": "@substring(coalesce(item()?['bodyPreview'],''), 0, min(1200, length(coalesce(item()?['bodyPreview'],''))))",
                },
            ),
            {"Get_thread_out": ["Succeeded"]},
        ),
        "Get_rubric": after(
            spo_file("Get_rubric", "crm-followup.txt"),
            {"Shape_thread": ["Succeeded"]},
        ),
        "Get_voice": after(
            spo_file("Get_voice", "voice.txt"), {"Get_rubric": ["Succeeded"]}
        ),
        "Init_Bundle": after(
            compose(
                "Init_Bundle",
                {
                    "today": "@{outputs('Today')}",
                    "contact": {
                        "name": "@{items('For_each_contact')?['Contact']}",
                        "email": "@{items('For_each_contact')?['Email']}",
                        "company": "@{items('For_each_contact')?['Company']}",
                        "stage": "@{items('For_each_contact')?['Stage']}",
                        "lastTouch": "@{items('For_each_contact')?['LastTouch']}",
                        "nextTouch": "@{items('For_each_contact')?['NextTouch']}",
                        "notes": "@{items('For_each_contact')?['Notes']}",
                    },
                    "thread": "@body('Shape_thread')",
                },
            ),
            {"Get_voice": ["Succeeded"]},
        ),
        "Claude": after(
            claude_call(
                "Claude",
                "@{concat(body('Get_rubric'), '\n\n---\n\n', body('Get_voice'))}",
                "@{string(outputs('Init_Bundle'))}",
                max_tokens=1200,
            ),
            {"Init_Bundle": ["Succeeded"]},
        ),
        "Parse_response": after(
            parse_json("Parse_response", "@body('Claude')", RESPONSE_SCHEMA),
            {"Claude": ["Succeeded"]},
        ),
        "Parse_draft": after(
            parse_json(
                "Parse_draft",
                "@body('Parse_response')?['content'][0]['text']",
                DRAFT_SCHEMA,
            ),
            {"Parse_response": ["Succeeded"]},
        ),
        # A model skip is a result, not an error.
        "If_not_skipped": after(
            condition(
                "If_not_skipped",
                {"equals": ["@coalesce(body('Parse_draft')?['skip'], '')", ""]},
                actions={
                    # Graph POST /me/messages creates a Draft. It sends nothing.
                    "Create_draft": graph(
                        "Create_draft",
                        "POST",
                        "https://graph.microsoft.com/v1.0/me/messages",
                        {
                            "subject": "@{body('Parse_draft')?['subject']}",
                            "body": {
                                # Plain text: the rubric emits \n breaks, and
                                # HTML collapses them into one paragraph.
                                "contentType": "Text",
                                "content": "@{body('Parse_draft')?['body']}",
                            },
                            "toRecipients": [
                                {
                                    "emailAddress": {
                                        "address": "@{items('For_each_contact')?['Email']}"
                                    }
                                }
                            ],
                        },
                        connector="office365",
                    ),
                    "Move_draft": after(
                        graph(
                            "Move_draft",
                            "POST",
                            "https://graph.microsoft.com/v1.0/me/messages/@{body('Create_draft')?['id']}/move",
                            {"destinationId": "REPLACE_CRM_FOLLOWUPS_FOLDER_ID"},
                            connector="office365",
                        ),
                        {"Create_draft": ["Succeeded"]},
                    ),
                    "Record_drafted": after(
                        append_var(
                            "Record_drafted",
                            "Drafted",
                            "@{items('For_each_contact')?['Contact']}",
                        ),
                        {"Move_draft": ["Succeeded"]},
                    ),
                    "Update_touch": after(
                        excel_update(
                            "Update_touch",
                            "tblCRM",
                            "RowID",
                            "@{items('For_each_contact')?['RowID']}",
                            {
                                "LastTouch": "@{outputs('Today')}",
                                # Set before a human reviews: the bot has done
                                # its job for this contact today, and leaving
                                # the date would regenerate the same draft
                                # tomorrow morning.
                                "NextTouch": "@{convertFromUtc(addDays(utcNow(), if(equals(toLower(coalesce(items('For_each_contact')?['Stage'],'')), 'negotiation'), 2, if(equals(toLower(coalesce(items('For_each_contact')?['Stage'],'')), 'proposal sent'), 4, if(equals(toLower(coalesce(items('For_each_contact')?['Stage'],'')), 'engaged'), 5, 7)))), '%s', 'yyyy-MM-dd')}"
                                % TZ,
                            },
                        ),
                        {"Record_drafted": ["Succeeded"]},
                    ),
                },
                else_actions={
                    "Record_skip": append_var(
                        "Record_skip",
                        "Skipped",
                        {
                            "name": "@{items('For_each_contact')?['Contact']}",
                            "reason": "@{body('Parse_draft')?['skip']}",
                        },
                    ),
                    "Push_next_touch": after(
                        excel_update(
                            "Push_next_touch",
                            "tblCRM",
                            "RowID",
                            "@{items('For_each_contact')?['RowID']}",
                            {
                                "NextTouch": "@{convertFromUtc(addDays(utcNow(), 5), '%s', 'yyyy-MM-dd')}"
                                % TZ
                            },
                        ),
                        {"Record_skip": ["Succeeded"]},
                    ),
                },
            ),
            {"Parse_draft": ["Succeeded"]},
        ),
    }

    try_actions = {
        "Today": compose(
            "Today", "@{convertFromUtc(utcNow(), '%s', 'yyyy-MM-dd')}" % TZ
        ),
        "Init_Drafted": after(
            init_var("Init_Drafted", "Drafted", "array", []), {"Today": ["Succeeded"]}
        ),
        "Init_Skipped": after(
            init_var("Init_Skipped", "Skipped", "array", []),
            {"Init_Drafted": ["Succeeded"]},
        ),
        "List_crm": after(
            excel_list("List_crm", "tblCRM"), {"Init_Skipped": ["Succeeded"]}
        ),
        "Filter_due": after(
            query(
                "Filter_due",
                "@body('List_crm')?['value']",
                # The blank-email clause matters: an empty address is a Graph
                # 400 that fails the run partway through the loop.
                "@and(not(empty(trim(coalesce(item()?['NextTouch'], '')))), lessOrEquals(item()?['NextTouch'], outputs('Today')), not(contains(createArray('closed','lost','won'), toLower(coalesce(item()?['Stage'], '')))), not(empty(trim(coalesce(item()?['Email'], '')))))",
            ),
            {"List_crm": ["Succeeded"]},
        ),
        "For_each_contact": after(
            foreach(
                "For_each_contact",
                # 15 is already more than anyone reviews properly in one
                # sitting; the rest reappear tomorrow.
                "@take(body('Filter_due'), 15)",
                per_contact,
                concurrency=1,
            ),
            {"Filter_due": ["Succeeded"]},
        ),
        "Build_skip_lines": after(
            select(
                "Build_skip_lines",
                "@variables('Skipped')",
                "@concat('• ', coalesce(item()?['name'],''), ' — ', coalesce(item()?['reason'],''))",
            ),
            {"For_each_contact": ["Succeeded"]},
        ),
        "Post_digest": after(
            teams_dm(
                "Post_digest",
                "REPLACE_fabiana@taasflow.com",
                "@{concat('CRM follow-up · ', outputs('Today'), '\n\n', string(length(variables('Drafted'))), ' drafted → Outlook / CRM-Followups\n', join(variables('Drafted'), ', '), '\n\n', string(length(variables('Skipped'))), ' skipped:\n', join(body('Build_skip_lines'), '\n'))}",
            ),
            {"Build_skip_lines": ["Succeeded"]},
        ),
        "Log_ok": after(
            log_ok(
                "BOT-04",
                "@{concat('drafted ', string(length(variables('Drafted'))), ', skipped ', string(length(variables('Skipped'))))}",
            ),
            {"Post_digest": ["Succeeded"]},
        ),
    }

    return {
        "name": "BOT-04 CRM Follow-Up",
        "conns": [
            APIS["sharepointonline"],
            APIS["office365"],
            APIS["teams"],
            APIS["excelonlinebusiness"],
        ],
        "params": [
            "taas_AnthropicKey",
            "taas_WorkbookPath",
            "taas_SiteUrl",
            "taas_JohnUpn",
        ],
        "trigger": recurrence(
            "Week",
            1,
            {
                "hours": ["8"],
                "minutes": [30],
                "weekDays": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
            },
        ),
        "actions": wrap_try_catch("BOT-04", "BOT-04 CRM Follow-Up", try_actions),
    }


# ==========================================================================
# BOT-05 · RAID <-> Attio Sync
# ==========================================================================

SYNC_SCHEMA = {
    "type": "object",
    "properties": {
        "link": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rowId": {"type": "string"},
                    "attioId": {"type": "string"},
                    "why": {"type": "string"},
                },
            },
        },
        "create_attio": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rowId": {"type": "string"},
                    "title": {"type": "string"},
                    "assignee": {"type": "string"},
                    "deadline_at": {"type": "string"},
                },
            },
        },
        "create_raid": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "attioId": {"type": "string"},
                    "table": {"type": "string"},
                    "client": {"type": "string"},
                    "item": {"type": "string"},
                    "owner": {"type": "string"},
                    "due": {"type": "string"},
                },
            },
        },
        # Every ask must be executable: `commit 2` runs it exactly as written.
        "ask": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                    "item": {"type": "string"},
                    "action": {"type": "string"},
                    "rowId": {"type": "string"},
                    "attioId": {"type": "string"},
                    "table": {"type": "string"},
                    "client": {"type": "string"},
                    "item_text": {"type": "string"},
                    "owner": {"type": "string"},
                    "due": {"type": "string"},
                    "title": {"type": "string"},
                    "assignee": {"type": "string"},
                    "deadline_at": {"type": "string"},
                },
            },
        },
    },
}


def bot05():
    apply_actions = {
        "For_each_link": foreach(
            "For_each_link",
            "@body('Parse_sync')?['link']",
            {
                # The rubric forbids inventing ids; the flow should not rely on
                # that being honoured.
                "If_attio_id_real": condition(
                    "If_attio_id_real",
                    {
                        "contains": [
                            "@outputs('KnownAttioIds')",
                            "@items('For_each_link')?['attioId']",
                        ]
                    },
                    actions={
                        "Link_row": excel_update(
                            "Link_row",
                            "tblWorkplan",
                            "RowID",
                            "@{items('For_each_link')?['rowId']}",
                            {"AttioID": "@{items('For_each_link')?['attioId']}"},
                        )
                    },
                )
            },
            concurrency=1,
        ),
        "For_each_create_attio": after(
            foreach(
                "For_each_create_attio",
                "@body('Parse_sync')?['create_attio']",
                {
                    "Create_attio_task": {
                        "type": "Http",
                        "inputs": {
                            "method": "POST",
                            "uri": "https://api.attio.com/v2/tasks",
                            "headers": {
                                "Authorization": "Bearer @{parameters('taas_AttioKey')}",
                                "content-type": "application/json",
                            },
                            "body": {
                                "data": {
                                    "content": "@{items('For_each_create_attio')?['title']}",
                                    "format": "plaintext",
                                    "deadline_at": "@{items('For_each_create_attio')?['deadline_at']}",
                                    "is_completed": False,
                                }
                            },
                        },
                        "metadata": meta("Create_attio_task"),
                    },
                    # Write the id back in the same iteration, or tomorrow
                    # night the row is unmatched again and you create a second
                    # task, then a third.
                    "Write_back_id": after(
                        excel_update(
                            "Write_back_id",
                            "tblWorkplan",
                            "RowID",
                            "@{items('For_each_create_attio')?['rowId']}",
                            {
                                "AttioID": "@{body('Create_attio_task')?['data']?['id']?['task_id']}"
                            },
                        ),
                        {"Create_attio_task": ["Succeeded"]},
                    ),
                },
                concurrency=1,
            ),
            {"For_each_link": ["Succeeded"]},
        ),
        "For_each_create_raid": after(
            foreach(
                "For_each_create_raid",
                "@body('Parse_sync')?['create_raid']",
                {
                    "Add_raid_row": excel_add(
                        "Add_raid_row",
                        "tblWorkplan",
                        {
                            "RowID": "@{guid()}",
                            "Client": "@{items('For_each_create_raid')?['client']}",
                            "Item": "@{items('For_each_create_raid')?['item']}",
                            "Owner": "@{items('For_each_create_raid')?['owner']}",
                            "Due": "@{items('For_each_create_raid')?['due']}",
                            "Status": "Open",
                            "AttioID": "@{items('For_each_create_raid')?['attioId']}",
                            # Lets you always find what this flow created.
                            "AddedBy": "sync",
                            "AddedAt": "@{utcNow()}",
                        },
                    )
                },
                concurrency=1,
            ),
            {"For_each_create_attio": ["Succeeded"]},
        ),
        "Build_ask_lines": after(
            numbered_lines("Build_ask_lines", "body('Parse_sync')?['ask']"),
            {"For_each_create_raid": ["Succeeded"]},
        ),
        "If_asks": after(
            condition(
                "If_asks",
                {"greater": ["@length(body('Parse_sync')?['ask'])", 0]},
                actions={
                    "Get_ask_queue": spo_get_items(
                        "Get_ask_queue",
                        "AgentState",
                        "Title eq 'attio-sync-ask-queue'",
                        1,
                    ),
                    "Save_ask_queue": after(
                        spo_update(
                            "Save_ask_queue",
                            "AgentState",
                            "@{first(body('Get_ask_queue')?['value'])?['ID']}",
                            {
                                "Title": "attio-sync-ask-queue",
                                "Value": "@{string(body('Parse_sync')?['ask'])}",
                            },
                        ),
                        {"Get_ask_queue": ["Succeeded"]},
                    ),
                    "Post_asks": after(
                        teams_dm(
                            "Post_asks",
                            JOHN,
                            "@{concat('RAID ⇄ Attio sync needs you:\n', join(body('Build_ask_lines'), '\n'), '\n\nreply: commit 1,3')}",
                        ),
                        {"Save_ask_queue": ["Succeeded"]},
                    ),
                },
            ),
            {"Build_ask_lines": ["Succeeded"]},
        ),
    }

    sync_actions = {
        "Get_rubric": spo_file("Get_rubric", "raid-attio-sync.txt"),
        "Init_InputBundle": after(
            init_var(
                "Init_InputBundle",
                "InputBundle",
                "object",
                {
                    "runDate": "@{convertFromUtc(utcNow(), '%s', 'yyyy-MM-dd')}" % TZ,
                    "unmatched_raid": "@take(body('Unmatched_raid'), 50)",
                    "unmatched_attio": "@take(body('Unmatched_attio'), 50)",
                },
            ),
            {"Get_rubric": ["Succeeded"]},
        ),
        "Claude": after(
            claude_call(
                "Claude",
                "@{body('Get_rubric')}",
                "@{string(variables('InputBundle'))}",
                max_tokens=3000,
            ),
            {"Init_InputBundle": ["Succeeded"]},
        ),
        "Parse_response": after(
            parse_json("Parse_response", "@body('Claude')", RESPONSE_SCHEMA),
            {"Claude": ["Succeeded"]},
        ),
        "Check_complete": after(
            truncation_guard("Parse_response", "BOT-05"),
            {"Parse_response": ["Succeeded"]},
        ),
        "Parse_sync": after(
            parse_json(
                "Parse_sync",
                "@body('Parse_response')?['content'][0]['text']",
                SYNC_SCHEMA,
            ),
            {"Check_complete": ["Succeeded"]},
        ),
        "Apply_all": after(
            scope("Apply_all", apply_actions), {"Parse_sync": ["Succeeded"]}
        ),
    }

    try_actions = {
        "Get_cursor": spo_get_items(
            "Get_cursor", "AgentState", "Title eq 'attio-sync-cursor'", 1
        ),
        "Init_Cursor": after(
            init_var(
                "Init_Cursor",
                "Cursor",
                "string",
                "@{coalesce(first(body('Get_cursor')?['value'])?['Value'], addDays(utcNow(), -1))}",
            ),
            {"Get_cursor": ["Succeeded"]},
        ),
        "List_workplan": after(
            excel_list("List_workplan", "tblWorkplan"), {"Init_Cursor": ["Succeeded"]}
        ),
        "List_crm": after(
            excel_list("List_crm", "tblCRM"), {"List_workplan": ["Succeeded"]}
        ),
        "Get_attio_tasks": after(
            {
                "type": "Http",
                "inputs": {
                    "method": "GET",
                    "uri": "https://api.attio.com/v2/tasks?limit=100",
                    "headers": {
                        "Authorization": "Bearer @{parameters('taas_AttioKey')}"
                    },
                    "retryPolicy": {
                        "type": "exponential",
                        "count": 2,
                        "interval": "PT10S",
                    },
                },
                "metadata": meta("Get_attio_tasks"),
            },
            {"List_crm": ["Succeeded"]},
        ),
        "Filter_attio_recent": after(
            query(
                "Filter_attio_recent",
                "@coalesce(body('Get_attio_tasks')?['data'], json('[]'))",
                "@greater(coalesce(item()?['updated_at'], item()?['created_at']), variables('Cursor'))",
            ),
            {"Get_attio_tasks": ["Succeeded"]},
        ),
        "KnownAttioIds": after(
            select(
                "KnownAttioIds",
                "@body('Filter_attio_recent')",
                "@coalesce(item()?['id']?['task_id'], item()?['id'])",
            ),
            {"Filter_attio_recent": ["Succeeded"]},
        ),
        "Unmatched_raid": after(
            query(
                "Unmatched_raid",
                "@body('List_workplan')?['value']",
                "@and(empty(trim(coalesce(item()?['AttioID'], ''))), not(equals(toLower(coalesce(item()?['Status'],'')), 'done')))",
            ),
            {"KnownAttioIds": ["Succeeded"]},
        ),
        "LinkedIds": after(
            select(
                "LinkedIds",
                "@body('List_workplan')?['value']",
                "@coalesce(item()?['AttioID'], '')",
            ),
            {"Unmatched_raid": ["Succeeded"]},
        ),
        "Unmatched_attio": after(
            query(
                "Unmatched_attio",
                "@body('Filter_attio_recent')",
                "@not(contains(body('LinkedIds'), coalesce(item()?['id']?['task_id'], item()?['id'])))",
            ),
            {"LinkedIds": ["Succeeded"]},
        ),
        # Most nights, after the first week, this is what happens.
        "If_leftovers": after(
            condition(
                "If_leftovers",
                {
                    "greater": [
                        "@add(length(body('Unmatched_raid')), length(body('Unmatched_attio')))",
                        0,
                    ]
                },
                actions=sync_actions,
            ),
            {"Unmatched_attio": ["Succeeded"]},
        ),
        "Save_cursor": after(
            spo_update(
                "Save_cursor",
                "AgentState",
                "@{first(body('Get_cursor')?['value'])?['ID']}",
                {"Title": "attio-sync-cursor", "Value": "@{utcNow()}"},
            ),
            {"If_leftovers": ["Succeeded"]},
        ),
        "Log_ok": after(
            log_ok(
                "BOT-05",
                "@{concat('unmatched raid ', string(length(body('Unmatched_raid'))), ' · unmatched attio ', string(length(body('Unmatched_attio'))))}",
            ),
            {"Save_cursor": ["Succeeded"]},
        ),
    }

    return {
        "name": "BOT-05 RAID Attio Sync",
        "conns": [
            APIS["sharepointonline"],
            APIS["teams"],
            APIS["excelonlinebusiness"],
        ],
        "params": [
            "taas_AnthropicKey",
            "taas_AttioKey",
            "taas_WorkbookPath",
            "taas_SiteUrl",
            "taas_JohnUpn",
        ],
        "trigger": recurrence("Day", 1, {"hours": ["23"], "minutes": [0]}),
        "actions": wrap_try_catch("BOT-05", "BOT-05 RAID Attio Sync", try_actions),
    }


# ==========================================================================
# BOT-06 · DNS Sentinel  (pure PA)
# ==========================================================================


def bot06():
    alert_actions = {
        "If_mx_gone": condition(
            "If_mx_gone",
            {
                "and": [
                    {"equals": ["@items('For_each_type')", "MX"]},
                    {"equals": ["@outputs('Current')", ""]},
                ]
            },
            actions={
                "Alert_mx": teams_dm(
                    "Alert_mx",
                    JOHN,
                    "@{concat('🚨 ', items('For_each_domain')?['Title'], ' MX RECORDS GONE — email down.\n\nFix: registrar → DNS → MX record\n  ', replace(items('For_each_domain')?['Title'], '.', '-'), '.mail.protection.outlook.com\n  priority 0\n\nWas: ', first(body('Get_baseline')?['value'])?['Value'])}",
                )
            },
            else_actions={
                "Alert_drift": teams_dm(
                    "Alert_drift",
                    JOHN,
                    "@{concat(items('For_each_domain')?['Title'], ' ', items('For_each_type'), ' changed\n  was: ', first(body('Get_baseline')?['value'])?['Value'], '\n  now: ', outputs('Current'))}",
                )
            },
        ),
        # Two channels because this is the alert that matters at 03:00 and
        # Teams push is not reliable enough to be the only path.
        "Alert_slack": after(
            {
                "type": "Http",
                "inputs": {
                    "method": "POST",
                    "uri": "https://slack.com/api/chat.postMessage",
                    "headers": {
                        "Authorization": "Bearer REPLACE_SLACK_BOT_TOKEN",
                        "content-type": "application/json",
                    },
                    "body": {
                        "channel": "#alerts",
                        "text": "@{concat(items('For_each_domain')?['Title'], ' ', items('For_each_type'), ' changed — was: ', first(body('Get_baseline')?['value'])?['Value'], ' now: ', outputs('Current'))}",
                    },
                },
                "metadata": meta("Alert_slack"),
            },
            {"If_mx_gone": ["Succeeded"]},
        ),
        # The baseline stays until you explicitly accept it. Drift silently
        # becoming the new baseline is how monitoring systems lie to you.
        "Get_drift": after(
            spo_get_items(
                "Get_drift",
                "AgentState",
                "Title eq '@{outputs('StateKey')}-drift'",
                1,
            ),
            {"Alert_slack": ["Succeeded", "Failed"]},
        ),
        "If_drift_exists": after(
            condition(
                "If_drift_exists",
                {"greater": ["@length(body('Get_drift')?['value'])", 0]},
                actions={
                    "Update_drift": spo_update(
                        "Update_drift",
                        "AgentState",
                        "@{first(body('Get_drift')?['value'])?['ID']}",
                        {
                            "Title": "@{outputs('StateKey')}-drift",
                            "Value": "@{outputs('Current')}",
                        },
                    )
                },
                else_actions={
                    "Create_drift": spo_create(
                        "Create_drift",
                        "AgentState",
                        {
                            "Title": "@{outputs('StateKey')}-drift",
                            "Value": "@{outputs('Current')}",
                        },
                    )
                },
            ),
            {"Get_drift": ["Succeeded"]},
        ),
        "Bump_changes": after(
            {
                "type": "IncrementVariable",
                "inputs": {"name": "Changes", "value": 1},
                "metadata": meta("Bump_changes"),
            },
            {"If_drift_exists": ["Succeeded"]},
        ),
    }

    per_type = {
        "Resolve": {
            "type": "Http",
            "inputs": {
                "method": "GET",
                "uri": "https://dns.google/resolve?name=@{items('For_each_domain')?['Title']}&type=@{items('For_each_type')}",
                "retryPolicy": {
                    "type": "exponential",
                    "count": 2,
                    "interval": "PT10S",
                },
            },
            "metadata": meta("Resolve"),
        },
        # DNS answers come back in arbitrary order. sort() is the load-bearing
        # function here — without it this pages you every 30 minutes forever.
        # coalesce matters too: a domain with no TXT records returns no
        # 'Answer' key at all and the Select throws.
        "Extract_data": after(
            select(
                "Extract_data",
                "@coalesce(body('Resolve')?['Answer'], json('[]'))",
                "@toLower(coalesce(item()?['data'], ''))",
            ),
            {"Resolve": ["Succeeded"]},
        ),
        "Current": after(
            compose("Current", "@{join(sort(body('Extract_data')), '|')}"),
            {"Extract_data": ["Succeeded"]},
        ),
        "StateKey": after(
            compose(
                "StateKey",
                "dns-@{items('For_each_domain')?['Title']}-@{items('For_each_type')}",
            ),
            {"Current": ["Succeeded"]},
        ),
        "Get_baseline": after(
            spo_get_items(
                "Get_baseline", "AgentState", "Title eq '@{outputs('StateKey')}'", 1
            ),
            {"StateKey": ["Succeeded"]},
        ),
        "If_first_run": after(
            condition(
                "If_first_run",
                {"equals": ["@length(body('Get_baseline')?['value'])", 0]},
                # Seeding a baseline is not a change. A first run that pages
                # you for every record of every domain is a first run that
                # gets the flow turned off.
                actions={
                    "Seed_baseline": spo_create(
                        "Seed_baseline",
                        "AgentState",
                        {
                            "Title": "@{outputs('StateKey')}",
                            "Value": "@{outputs('Current')}",
                        },
                    )
                },
                else_actions={
                    "If_changed": condition(
                        "If_changed",
                        {
                            "not": {
                                "equals": [
                                    "@outputs('Current')",
                                    "@first(body('Get_baseline')?['value'])?['Value']",
                                ]
                            }
                        },
                        actions=alert_actions,
                    )
                },
            ),
            {"Get_baseline": ["Succeeded"]},
        ),
    }

    try_actions = {
        "Init_Changes": init_var("Init_Changes", "Changes", "integer", 0),
        "Types": after(
            compose("Types", ["MX", "NS", "TXT", "A"]), {"Init_Changes": ["Succeeded"]}
        ),
        "Get_domains": after(
            spo_get_items("Get_domains", "Domains", None, 100), {"Types": ["Succeeded"]}
        ),
        "For_each_domain": after(
            foreach(
                "For_each_domain",
                "@body('Get_domains')?['value']",
                {
                    "For_each_type": foreach(
                        "For_each_type", "@outputs('Types')", per_type, concurrency=1
                    )
                },
                # This loop writes to AgentState; parallel item creates on the
                # first run produce duplicate baseline rows.
                concurrency=1,
            ),
            {"Get_domains": ["Succeeded"]},
        ),
        # 48 runs a day. Logging only on change keeps the list usable — the
        # Power Automate run history already tells you the flow is alive.
        "If_log": after(
            condition(
                "If_log",
                {"greater": ["@variables('Changes')", 0]},
                actions={
                    "Log_ok": log_ok(
                        "BOT-06",
                        "@{concat(string(length(body('Get_domains')?['value'])), ' domains × 4 types · ', string(variables('Changes')), ' changes')}",
                    )
                },
            ),
            {"For_each_domain": ["Succeeded"]},
        ),
    }

    return {
        "name": "BOT-06 DNS Sentinel",
        "conns": [APIS["sharepointonline"], APIS["teams"]],
        "params": ["taas_SiteUrl", "taas_JohnUpn"],
        # No timezone or day restrictions: DNS breaks at 03:00 on a Sunday.
        "trigger": recurrence("Minute", 30, timezone=None),
        "actions": wrap_try_catch("BOT-06", "BOT-06 DNS Sentinel", try_actions),
    }


# ==========================================================================
# BOT-06b · Accept baseline
# ==========================================================================


def bot06b():
    try_actions = {
        "StateKey": compose(
            "StateKey",
            "dns-@{triggerBody()?['text']}-@{triggerBody()?['text_1']}",
        ),
        "Get_drift": after(
            spo_get_items(
                "Get_drift", "AgentState", "Title eq '@{outputs('StateKey')}-drift'", 1
            ),
            {"StateKey": ["Succeeded"]},
        ),
        "Get_baseline": after(
            spo_get_items(
                "Get_baseline", "AgentState", "Title eq '@{outputs('StateKey')}'", 1
            ),
            {"Get_drift": ["Succeeded"]},
        ),
        "If_drift_found": after(
            condition(
                "If_drift_found",
                {"greater": ["@length(body('Get_drift')?['value'])", 0]},
                actions={
                    "Accept_baseline": spo_update(
                        "Accept_baseline",
                        "AgentState",
                        "@{first(body('Get_baseline')?['value'])?['ID']}",
                        {
                            "Title": "@{outputs('StateKey')}",
                            "Value": "@{first(body('Get_drift')?['value'])?['Value']}",
                        },
                    ),
                    "Clear_drift": after(
                        spo_update(
                            "Clear_drift",
                            "AgentState",
                            "@{first(body('Get_drift')?['value'])?['ID']}",
                            {
                                "Title": "@{outputs('StateKey')}-drift",
                                "Value": "",
                            },
                        ),
                        {"Accept_baseline": ["Succeeded"]},
                    ),
                    "Confirm": after(
                        teams_dm(
                            "Confirm",
                            JOHN,
                            "@{concat('baseline accepted for ', triggerBody()?['text'], ' ', triggerBody()?['text_1'])}",
                        ),
                        {"Clear_drift": ["Succeeded"]},
                    ),
                },
                else_actions={
                    "No_drift": teams_dm(
                        "No_drift",
                        JOHN,
                        "@{concat('no drift recorded for ', triggerBody()?['text'], ' ', triggerBody()?['text_1'], ' — nothing to accept')}",
                    )
                },
            ),
            {"Get_baseline": ["Succeeded"]},
        ),
        "Log_ok": after(
            log_ok("BOT-06b", "@{concat('accept ', outputs('StateKey'))}"),
            {"If_drift_found": ["Succeeded"]},
        ),
    }

    return {
        "name": "BOT-06b Accept DNS Baseline",
        "conns": [APIS["sharepointonline"], APIS["teams"]],
        "params": ["taas_SiteUrl", "taas_JohnUpn"],
        "trigger": manual_trigger(["Domain", "Type"]),
        "actions": wrap_try_catch(
            "BOT-06b", "BOT-06b Accept DNS Baseline", try_actions
        ),
    }


# ==========================================================================
# Commit flows — the `commit 1,3` half of Bots 1 and 5
# ==========================================================================
#
# Trigger is a button with a text input rather than a Teams chat trigger.
# The build book describes replying "commit 1,3" in the Flow bot thread, and
# that reads better, but "When a new chat message is added" does not reliably
# fire on replies in the Flow bot conversation — and a commit flow that
# silently never runs loses the queued items with no error anywhere. The
# button works from the same phone, in the same moment, with no chat-id
# plumbing. Swap the trigger later if you confirm the chat trigger fires;
# nothing below the trigger changes.

COMMIT_INPUT = "@{coalesce(triggerBody()?['text'], '')}"


def parse_indices(name):
    """'commit 1,3' / '1, 3' / '2' -> ['1','3'] — 1-based, as typed."""
    return compose(
        name,
        "@split(replace(replace(toLower(trim(coalesce(triggerBody()?['text'], ''))), 'commit', ''), ' ', ''), ',')",
    )


def remainder_actions(queue_expr, after_name):
    """Rebuild the queue without the committed entries.

    Filter array cannot see an index, so filter over range() and map back.
    Rewriting the queue is what stops a second `commit 1` double-writing.
    """
    return {
        "Filter_remaining_idx": after(
            query(
                "Filter_remaining_idx",
                "@range(0, length(%s))" % queue_expr,
                "@not(contains(variables('CommittedIdx'), item()))",
            ),
            {after_name: ["Succeeded"]},
        ),
        "Build_remaining": after(
            select(
                "Build_remaining",
                "@body('Filter_remaining_idx')",
                "@%s[item()]" % queue_expr,
            ),
            {"Filter_remaining_idx": ["Succeeded"]},
        ),
    }


def bot01b():
    row = {
        "RowID": "@{guid()}",
        "Client": "@{outputs('Row')?['client']}",
        "Item": "@{outputs('Row')?['item']}",
        "Owner": "@{outputs('Row')?['owner']}",
        "Due": "@{outputs('Row')?['due']}",
        "Priority": "@{outputs('Row')?['priority']}",
        "Status": "Open",
        "Source": "@{outputs('Row')?['source']}",
        "AddedBy": "raid-updater-commit",
        "AddedAt": "@{utcNow()}",
    }

    per_index = {
        "Idx": compose(
            "Idx", "@{sub(int(trim(items('For_each_index'))), 1)}"
        ),
        # `commit 9` against a 3-item queue must not fail the flow.
        "If_in_range": after(
            condition(
                "If_in_range",
                {
                    "and": [
                        {"greaterOrEquals": ["@int(outputs('Idx'))", 0]},
                        {
                            "less": [
                                "@int(outputs('Idx'))",
                                "@length(outputs('Queue'))",
                            ]
                        },
                    ]
                },
                actions={
                    "Row": compose("Row", "@outputs('Queue')[int(outputs('Idx'))]"),
                    "Switch_table": after(
                        {
                            "type": "Switch",
                            "expression": "@outputs('Row')?['table']",
                            "cases": {
                                "Workplan": {
                                    "case": "tblWorkplan",
                                    "actions": {
                                        "Commit_workplan": excel_add(
                                            "Commit_workplan", "tblWorkplan", row
                                        )
                                    },
                                },
                                "WeeklyRAID": {
                                    "case": "tblWeeklyRAID",
                                    "actions": {
                                        "Commit_weekly": excel_add(
                                            "Commit_weekly", "tblWeeklyRAID", row
                                        )
                                    },
                                },
                                "CRM": {
                                    "case": "tblCRM",
                                    "actions": {
                                        "Commit_crm": excel_add(
                                            "Commit_crm", "tblCRM", row
                                        )
                                    },
                                },
                            },
                            # A queue entry with an empty table cannot be
                            # written; it stays in the queue rather than
                            # landing in the wrong one.
                            "default": {"actions": {}},
                            "metadata": meta("Switch_table"),
                        },
                        {"Row": ["Succeeded"]},
                    ),
                    "Mark_committed": after(
                        append_var(
                            "Mark_committed", "CommittedIdx", "@int(outputs('Idx'))"
                        ),
                        {"Switch_table": ["Succeeded"]},
                    ),
                    "Record_name": after(
                        append_var(
                            "Record_name", "Committed", "@{outputs('Row')?['item']}"
                        ),
                        {"Mark_committed": ["Succeeded"]},
                    ),
                },
            ),
            {"Idx": ["Succeeded"]},
        ),
    }

    try_actions = {
        "Init_CommittedIdx": init_var(
            "Init_CommittedIdx", "CommittedIdx", "array", []
        ),
        "Init_Committed": after(
            init_var("Init_Committed", "Committed", "array", []),
            {"Init_CommittedIdx": ["Succeeded"]},
        ),
        "Get_queue": after(
            spo_get_items(
                "Get_queue", "AgentState", "Title eq 'raid-updater-queue'", 1
            ),
            {"Init_Committed": ["Succeeded"]},
        ),
        "Queue": after(
            compose(
                "Queue",
                "@json(coalesce(first(body('Get_queue')?['value'])?['Value'], '[]'))",
            ),
            {"Get_queue": ["Succeeded"]},
        ),
        "Indices": after(parse_indices("Indices"), {"Queue": ["Succeeded"]}),
        "For_each_index": after(
            foreach("For_each_index", "@outputs('Indices')", per_index, concurrency=1),
            {"Indices": ["Succeeded"]},
        ),
    }
    try_actions.update(remainder_actions("outputs('Queue')", "For_each_index"))
    try_actions.update(
        {
            "Save_queue": after(
                spo_update(
                    "Save_queue",
                    "AgentState",
                    "@{first(body('Get_queue')?['value'])?['ID']}",
                    {
                        "Title": "raid-updater-queue",
                        "Value": "@{string(body('Build_remaining'))}",
                    },
                ),
                {"Build_remaining": ["Succeeded"]},
            ),
            "Confirm": after(
                teams_dm(
                    "Confirm",
                    JOHN,
                    "@{concat('Committed ', string(length(variables('Committed'))), ':\n', join(variables('Committed'), '\n'), '\n\n', string(length(body('Build_remaining'))), ' left in the queue.')}",
                ),
                {"Save_queue": ["Succeeded"]},
            ),
            "Log_ok": after(
                log_ok(
                    "BOT-01b",
                    "@{concat('committed ', string(length(variables('Committed'))), ', remaining ', string(length(body('Build_remaining'))))}",
                ),
                {"Confirm": ["Succeeded"]},
            ),
        }
    )

    return {
        "name": "BOT-01b Commit",
        "conns": [
            APIS["sharepointonline"],
            APIS["teams"],
            APIS["excelonlinebusiness"],
        ],
        "params": ["taas_WorkbookPath", "taas_SiteUrl", "taas_JohnUpn"],
        "trigger": manual_trigger(["Items to commit (e.g. 1,3)"]),
        "actions": wrap_try_catch("BOT-01b", "BOT-01b Commit", try_actions),
    }


def bot05b():
    per_index = {
        "Idx": compose("Idx", "@{sub(int(trim(items('For_each_index'))), 1)}"),
        "If_in_range": after(
            condition(
                "If_in_range",
                {
                    "and": [
                        {"greaterOrEquals": ["@int(outputs('Idx'))", 0]},
                        {
                            "less": [
                                "@int(outputs('Idx'))",
                                "@length(outputs('Queue'))",
                            ]
                        },
                    ]
                },
                actions={
                    "Row": compose("Row", "@outputs('Queue')[int(outputs('Idx'))]"),
                    "Switch_action": after(
                        {
                            "type": "Switch",
                            "expression": "@outputs('Row')?['action']",
                            "cases": {
                                "Link": {
                                    "case": "link",
                                    "actions": {
                                        "Link_row": excel_update(
                                            "Link_row",
                                            "tblWorkplan",
                                            "RowID",
                                            "@{outputs('Row')?['rowId']}",
                                            {
                                                "AttioID": "@{outputs('Row')?['attioId']}"
                                            },
                                        )
                                    },
                                },
                                "CreateAttio": {
                                    "case": "create_attio",
                                    "actions": {
                                        "Create_attio_task": {
                                            "type": "Http",
                                            "inputs": {
                                                "method": "POST",
                                                "uri": "https://api.attio.com/v2/tasks",
                                                "headers": {
                                                    "Authorization": "Bearer @{parameters('taas_AttioKey')}",
                                                    "content-type": "application/json",
                                                },
                                                "body": {
                                                    "data": {
                                                        "content": "@{outputs('Row')?['title']}",
                                                        "format": "plaintext",
                                                        "deadline_at": "@{outputs('Row')?['deadline_at']}",
                                                        "is_completed": False,
                                                    }
                                                },
                                            },
                                            "metadata": meta("Create_attio_task"),
                                        },
                                        # Same iteration, or tomorrow night
                                        # creates a second task.
                                        "Write_back_id": after(
                                            excel_update(
                                                "Write_back_id",
                                                "tblWorkplan",
                                                "RowID",
                                                "@{outputs('Row')?['rowId']}",
                                                {
                                                    "AttioID": "@{body('Create_attio_task')?['data']?['id']?['task_id']}"
                                                },
                                            ),
                                            {"Create_attio_task": ["Succeeded"]},
                                        ),
                                    },
                                },
                                "CreateRaid": {
                                    "case": "create_raid",
                                    "actions": {
                                        "Add_raid_row": excel_add(
                                            "Add_raid_row",
                                            "tblWorkplan",
                                            {
                                                "RowID": "@{guid()}",
                                                "Client": "@{outputs('Row')?['client']}",
                                                "Item": "@{outputs('Row')?['item_text']}",
                                                "Owner": "@{outputs('Row')?['owner']}",
                                                "Due": "@{outputs('Row')?['due']}",
                                                "Status": "Open",
                                                "AttioID": "@{outputs('Row')?['attioId']}",
                                                "AddedBy": "sync-commit",
                                                "AddedAt": "@{utcNow()}",
                                            },
                                        )
                                    },
                                },
                            },
                            # action "none" is a pure notification — approving
                            # it just clears it from the queue.
                            "default": {"actions": {}},
                            "metadata": meta("Switch_action"),
                        },
                        {"Row": ["Succeeded"]},
                    ),
                    "Mark_committed": after(
                        append_var(
                            "Mark_committed", "CommittedIdx", "@int(outputs('Idx'))"
                        ),
                        {"Switch_action": ["Succeeded"]},
                    ),
                    "Record_name": after(
                        append_var(
                            "Record_name", "Committed", "@{outputs('Row')?['item']}"
                        ),
                        {"Mark_committed": ["Succeeded"]},
                    ),
                },
            ),
            {"Idx": ["Succeeded"]},
        ),
    }

    try_actions = {
        "Init_CommittedIdx": init_var(
            "Init_CommittedIdx", "CommittedIdx", "array", []
        ),
        "Init_Committed": after(
            init_var("Init_Committed", "Committed", "array", []),
            {"Init_CommittedIdx": ["Succeeded"]},
        ),
        "Get_queue": after(
            spo_get_items(
                "Get_queue", "AgentState", "Title eq 'attio-sync-ask-queue'", 1
            ),
            {"Init_Committed": ["Succeeded"]},
        ),
        "Queue": after(
            compose(
                "Queue",
                "@json(coalesce(first(body('Get_queue')?['value'])?['Value'], '[]'))",
            ),
            {"Get_queue": ["Succeeded"]},
        ),
        "Indices": after(parse_indices("Indices"), {"Queue": ["Succeeded"]}),
        "For_each_index": after(
            foreach("For_each_index", "@outputs('Indices')", per_index, concurrency=1),
            {"Indices": ["Succeeded"]},
        ),
    }
    try_actions.update(remainder_actions("outputs('Queue')", "For_each_index"))
    try_actions.update(
        {
            "Save_queue": after(
                spo_update(
                    "Save_queue",
                    "AgentState",
                    "@{first(body('Get_queue')?['value'])?['ID']}",
                    {
                        "Title": "attio-sync-ask-queue",
                        "Value": "@{string(body('Build_remaining'))}",
                    },
                ),
                {"Build_remaining": ["Succeeded"]},
            ),
            "Confirm": after(
                teams_dm(
                    "Confirm",
                    JOHN,
                    "@{concat('Sync committed ', string(length(variables('Committed'))), ':\n', join(variables('Committed'), '\n'), '\n\n', string(length(body('Build_remaining'))), ' left in the queue.')}",
                ),
                {"Save_queue": ["Succeeded"]},
            ),
            "Log_ok": after(
                log_ok(
                    "BOT-05b",
                    "@{concat('committed ', string(length(variables('Committed'))), ', remaining ', string(length(body('Build_remaining'))))}",
                ),
                {"Confirm": ["Succeeded"]},
            ),
        }
    )

    return {
        "name": "BOT-05b Sync Commit",
        "conns": [
            APIS["sharepointonline"],
            APIS["teams"],
            APIS["excelonlinebusiness"],
        ],
        "params": [
            "taas_AttioKey",
            "taas_WorkbookPath",
            "taas_SiteUrl",
            "taas_JohnUpn",
        ],
        "trigger": manual_trigger(["Items to commit (e.g. 1,3)"]),
        "actions": wrap_try_catch("BOT-05b", "BOT-05b Sync Commit", try_actions),
    }


def bot02m():
    """The brief, on demand — same actions, button trigger.

    Both flows read the same rubric file, so they cannot drift.
    """
    f = bot02()
    f["name"] = "BOT-02m Brief on demand"
    f["trigger"] = manual_trigger()
    return f


# ==========================================================================
# Packaging
# ==========================================================================

FLOWS = [bot01, bot01b, bot02, bot02m, bot03, bot04, bot05, bot05b, bot06, bot06b]


def safe(name):
    return "".join(c for c in name if c.isalnum())


def build():
    if os.path.isdir(SRC):
        shutil.rmtree(SRC)
    os.makedirs(os.path.join(SRC, "Workflows"))
    os.makedirs(DIST, exist_ok=True)

    entries = []
    for fn in FLOWS:
        f = fn()
        wf_guid = guid("workflow:" + f["name"])
        filename = "%s-%s.json" % (safe(f["name"]), wf_guid.upper())
        payload = {
            "properties": {
                "connectionReferences": conn_refs(f["conns"]),
                "definition": definition(f["trigger"], f["actions"], f["params"]),
            },
            "schemaVersion": "1.0.0.0",
        }
        with open(os.path.join(SRC, "Workflows", filename), "w") as fh:
            json.dump(payload, fh, indent=2)
        entries.append((f["name"], wf_guid, filename))
        print("  flow  %-34s %s" % (f["name"], filename))

    with open(os.path.join(SRC, "customizations.xml"), "w") as fh:
        fh.write(customizations_xml(entries))
    with open(os.path.join(SRC, "solution.xml"), "w") as fh:
        fh.write(solution_xml(entries))
    with open(os.path.join(SRC, "[Content_Types].xml"), "w") as fh:
        fh.write(content_types_xml())

    zip_path = os.path.join(DIST, "%s_1_0_0_0.zip" % SOLUTION_NAME)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _, files in os.walk(SRC):
            for name in files:
                full = os.path.join(root, name)
                z.write(full, os.path.relpath(full, SRC))
    print("\n  zip   %s" % zip_path)
    return zip_path


def customizations_xml(entries):
    rows = []
    for name, wf_guid, filename in entries:
        rows.append(
            """    <Workflow WorkflowId="{%s}" Name="%s">
      <JsonFileName>/Workflows/%s</JsonFileName>
      <Type>1</Type>
      <Subprocess>0</Subprocess>
      <Category>5</Category>
      <Mode>0</Mode>
      <Scope>4</Scope>
      <OnDemand>0</OnDemand>
      <TriggerOnCreate>0</TriggerOnCreate>
      <TriggerOnDelete>0</TriggerOnDelete>
      <AsyncAutodelete>0</AsyncAutodelete>
      <SyncWorkflowLogOnFailure>0</SyncWorkflowLogOnFailure>
      <StateCode>0</StateCode>
      <StatusCode>1</StatusCode>
      <RunAs>1</RunAs>
      <IsTransacted>1</IsTransacted>
      <IntroducedVersion>1.0</IntroducedVersion>
      <IsCustomizable>1</IsCustomizable>
      <BusinessProcessType>0</BusinessProcessType>
      <IsCustomProcessingStepAllowedForOtherPublishers>1</IsCustomProcessingStepAllowedForOtherPublishers>
      <PrimaryEntity>none</PrimaryEntity>
      <LocalizedNames>
        <LocalizedName description="%s" languagecode="1033" />
      </LocalizedNames>
    </Workflow>"""
            % (wf_guid.upper(), name, filename, name)
        )
    return """<?xml version="1.0" encoding="utf-8"?>
<ImportExportXml version="9.2.24045.0" SolutionPackageVersion="9.2" languagecode="1033" generatedBy="TaaSFlow build.py" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <Entities />
  <Roles />
  <Workflows>
%s
  </Workflows>
  <FieldSecurityProfiles />
  <Templates />
  <EntityMaps />
  <EntityRelationships />
  <OrganizationSettings />
  <optionsets />
  <CustomControls />
  <EntityDataProviders />
  <Languages>
    <Language>1033</Language>
  </Languages>
</ImportExportXml>
""" % "\n".join(rows)


def solution_xml(entries):
    # StateCode 0 above imports every flow OFF. Turn them on one at a time,
    # after you have checked the connections and the placeholders.
    roots = "\n".join(
        '      <RootComponent type="29" id="{%s}" behavior="0" />' % g.upper()
        for _, g, _ in entries
    )
    return """<?xml version="1.0" encoding="utf-8"?>
<ImportExportXml version="9.2.24045.0" SolutionPackageVersion="9.2" languagecode="1033" generatedBy="TaaSFlow build.py" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <SolutionManifest>
    <UniqueName>{name}</UniqueName>
    <LocalizedNames>
      <LocalizedName description="{display}" languagecode="1033" />
    </LocalizedNames>
    <Descriptions>
      <Description description="TaaSFlow agent fleet — Part 1 (Bots 1-6)." languagecode="1033" />
    </Descriptions>
    <Version>{version}</Version>
    <Managed>0</Managed>
    <Publisher>
      <UniqueName>{pub}</UniqueName>
      <LocalizedNames>
        <LocalizedName description="{pubdisplay}" languagecode="1033" />
      </LocalizedNames>
      <Descriptions>
        <Description description="{pubdisplay}" languagecode="1033" />
      </Descriptions>
      <EMailAddress xsi:nil="true"></EMailAddress>
      <SupportingWebsiteUrl xsi:nil="true"></SupportingWebsiteUrl>
      <CustomizationPrefix>{prefix}</CustomizationPrefix>
      <CustomizationOptionValuePrefix>10000</CustomizationOptionValuePrefix>
      <Addresses>
        <Address>
          <AddressNumber>1</AddressNumber>
          <AddressTypeCode>1</AddressTypeCode>
          <City xsi:nil="true"></City>
          <County xsi:nil="true"></County>
          <Country xsi:nil="true"></Country>
          <Fax xsi:nil="true"></Fax>
          <FreightTermsCode xsi:nil="true"></FreightTermsCode>
          <ImportSequenceNumber xsi:nil="true"></ImportSequenceNumber>
          <Latitude xsi:nil="true"></Latitude>
          <Line1 xsi:nil="true"></Line1>
          <Line2 xsi:nil="true"></Line2>
          <Line3 xsi:nil="true"></Line3>
          <Longitude xsi:nil="true"></Longitude>
          <Name xsi:nil="true"></Name>
          <PostalCode xsi:nil="true"></PostalCode>
          <PostOfficeBox xsi:nil="true"></PostOfficeBox>
          <PrimaryContactName xsi:nil="true"></PrimaryContactName>
          <ShippingMethodCode xsi:nil="true"></ShippingMethodCode>
          <StateOrProvince xsi:nil="true"></StateOrProvince>
          <Telephone1 xsi:nil="true"></Telephone1>
          <Telephone2 xsi:nil="true"></Telephone2>
          <Telephone3 xsi:nil="true"></Telephone3>
          <TimeZoneRuleVersionNumber xsi:nil="true"></TimeZoneRuleVersionNumber>
          <UPSZone xsi:nil="true"></UPSZone>
          <UTCOffset xsi:nil="true"></UTCOffset>
          <UTCConversionTimeZoneCode xsi:nil="true"></UTCConversionTimeZoneCode>
        </Address>
        <Address>
          <AddressNumber>2</AddressNumber>
          <AddressTypeCode>1</AddressTypeCode>
          <City xsi:nil="true"></City>
          <County xsi:nil="true"></County>
          <Country xsi:nil="true"></Country>
          <Fax xsi:nil="true"></Fax>
          <FreightTermsCode xsi:nil="true"></FreightTermsCode>
          <ImportSequenceNumber xsi:nil="true"></ImportSequenceNumber>
          <Latitude xsi:nil="true"></Latitude>
          <Line1 xsi:nil="true"></Line1>
          <Line2 xsi:nil="true"></Line2>
          <Line3 xsi:nil="true"></Line3>
          <Longitude xsi:nil="true"></Longitude>
          <Name xsi:nil="true"></Name>
          <PostalCode xsi:nil="true"></PostalCode>
          <PostOfficeBox xsi:nil="true"></PostOfficeBox>
          <PrimaryContactName xsi:nil="true"></PrimaryContactName>
          <ShippingMethodCode xsi:nil="true"></ShippingMethodCode>
          <StateOrProvince xsi:nil="true"></StateOrProvince>
          <Telephone1 xsi:nil="true"></Telephone1>
          <Telephone2 xsi:nil="true"></Telephone2>
          <Telephone3 xsi:nil="true"></Telephone3>
          <TimeZoneRuleVersionNumber xsi:nil="true"></TimeZoneRuleVersionNumber>
          <UPSZone xsi:nil="true"></UPSZone>
          <UTCOffset xsi:nil="true"></UTCOffset>
          <UTCConversionTimeZoneCode xsi:nil="true"></UTCConversionTimeZoneCode>
        </Address>
      </Addresses>
    </Publisher>
    <RootComponents>
{roots}
    </RootComponents>
    <MissingDependencies />
  </SolutionManifest>
</ImportExportXml>
""".format(
        name=SOLUTION_NAME,
        display=SOLUTION_DISPLAY,
        version=SOLUTION_VERSION,
        pub=PUBLISHER,
        pubdisplay=PUBLISHER_DISPLAY,
        prefix=PREFIX,
        roots=roots,
    )


def content_types_xml():
    return """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="xml" ContentType="text/xml" />
  <Default Extension="json" ContentType="application/octet-stream" />
</Types>
"""


if __name__ == "__main__":
    print("Building %s %s\n" % (SOLUTION_DISPLAY, SOLUTION_VERSION))
    build()
    print("\nNext: ../README.md → 'Importing the solution'")
