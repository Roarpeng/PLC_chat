"""Siemens AF target for confirmed shared-resource contracts. Only generated identifiers enter SCL."""

from ..methods.resources import catalog
from .coordination import descendants, describe, unresolved
from .scope import HOST_DB, decl, global_db, scl

DB = "DB_AF_Resources"
D = f'"{DB}".'
H = f'"{HOST_DB}".'
TASK = H + "Task.TaskNo"
CANCEL = H + "Cmd.Cancel"
RESET = H + "Cmd.Reset"
REASONS = {
    "task_changed": 1,
    "cancel": 2,
    "release_timeout": 3,
    "conflict": 4,
    "invalid_task": 5,
    "wait_timeout": 6,
    "reentry": 7,
    "fault": 8,
}


def fields(ws):
    result = {
        "bLocked": "Bool",
        "diEpoch": "DInt",
        "iTripStation": "Int",
        "iTripStep": "Int",
        "diTripTask": "DInt",
        "iReason": "Int",
        "iTripZone": "Int",
        "bReview": "Bool",
        "diReviewEpoch": "DInt",
        "diReviewTask": "DInt",
        "iReviewStation": "Int",
        "iReviewStep": "Int",
        "bLastReview": "Bool",
        "bLastReset": "Bool",
        "bReadyForReview": "Bool",
    }
    for i, r in enumerate(ws.coordination.resources, 1):
        prefix = f"z{i}_"
        result.update(
            {
                prefix + "iOwner": "Int",
                prefix + "diTask": "DInt",
                prefix + "diTicket": "DInt",
                prefix + "bEntered": "Bool",
                prefix + "bReleasePending": "Bool",
            }
        )
        for j, _ in enumerate(r.members, 1):
            for tag in ("Request", "Inside", "Release", "Grant", "Waiting", "CheckExit"):
                result[prefix + f"m{j}_b{tag}"] = "Bool"
    return result


def db(ws):
    return global_db(DB, [decl(k, t, "") for k, t in fields(ws).items()])


def monitor(ws, table):
    reasons = {**REASONS, "restart": 9} if ws.coordination.restart else REASONS
    table["coordination"] = {**describe(ws), "db": DB, "reasons": reasons}
    for key, typ in fields(ws).items():
        if key.startswith(("bLast", "diReview", "iReview", "bReview")):
            continue
        name = D + key
        table["variables"][name] = {
            "node": name,
            "db": DB,
            "path": key,
            "type": typ,
            "kind": "resource",
            "label": key,
            "station": "",
        }


def ports(ws, sid):
    result = {"i_bResourceLocked": D + "bLocked"}
    for i, r in enumerate(ws.coordination.resources, 1):
        for j, m in enumerate(r.members, 1):
            if sid == m.station:
                result[f"i_bPermit{i}"] = D + f"z{i}_m{j}_bGrant"
    return result


def report_release(em):
    lines = []
    for i, r in enumerate(em.ws.coordination.resources, 1):
        for j, m in enumerate(r.members, 1):
            if m.station != em.st.station:
                continue
            released = " AND ".join(
                ("" if expected else "NOT ") + scl(k, em.out) for k, expected in m.release.items()
            )
            contacts = catalog(em.ws)[m.station]["contacts"]
            if any(unresolved(contacts[k]) for k in m.release):
                released = "FALSE"
            lines.append(f"{D}z{i}_m{j}_bRelease := {released};")
    return lines


def grant(ws, sid, step):
    if ws.coordination:
        for i, r in enumerate(ws.coordination.resources, 1):
            for j, m in enumerate(r.members, 1):
                if sid == m.station and step in m.request:
                    return f"#i_bPermit{i}"
    return ""


def startup(ws):
    if not ws or not ws.coordination or not ws.coordination.restart:
        return []
    lines = [
        f"{D}{key} := {value};"
        for key, value in {
            "bLocked": "TRUE",
            "iReason": 9,
            "iTripZone": 0,
            "diTripTask": 0,
            "iTripStation": -1,
            "iTripStep": -1,
            "diEpoch": 1,
            "bLastReset": "TRUE",
            "bLastReview": "TRUE",
        }.items()
    ]
    for i, r in enumerate(ws.coordination.resources, 1):
        for j, _ in enumerate(r.members, 1):
            lines.append(f"{D}z{i}_m{j}_bCheckExit := TRUE;")
    return lines


def central(ws, ems):
    statics = []
    lines = []
    ems = {em.st.station: em for em in ems}
    active = []
    ready = []
    emit = lines.append

    def trip(cond, reason, idx, sid):
        em = ems[sid]
        original_task = D + f"z{idx}_diTask" if reason == "task_changed" else TASK
        lines.extend(
            [
                f"IF NOT {D}bLocked AND ({cond}) THEN",
                f"    {D}bLocked := TRUE;",
                f"    {D}iReason := {REASONS[reason]};",
                f"    {D}iTripZone := {idx};",
                f"    {D}iTripStation := {em.st.number};",
                f"""    {D}iTripStep := {em.report("stepNo")};""",
                f"    {D}diTripTask := {original_task};",
                f"    IF {D}diEpoch >= 2147483647 THEN",
                f"        {D}diEpoch := 1;",
                "    ELSE",
                f"        {D}diEpoch := {D}diEpoch + 1;",
                "    END_IF;",
                "END_IF;",
            ]
        )

    def timer(name, condition):
        statics.append(decl(name, "TON_TIME", "资源超时"))
        emit(f"#{name}(IN := {condition}, PT := T#{ws.coordination.timeout_ms}ms);")
        return f"#{name}.Q"

    emit("// Shared resources: read the last completed EM cycle before allocating.")
    emit(f"{D}bReadyForReview := {D}bLocked;")
    for i, r in enumerate(ws.coordination.resources, 1):
        z = D + f"z{i}_"
        owner = z + "iOwner"
        ready.append(f"({owner} = 0)")
        emit(f"{z}bReleasePending := FALSE;")
        for j, m in enumerate(r.members, 1):
            em = ems[m.station]
            p = z + f"m{j}_b"
            emit(f"{p}Request := {em.report('stepNo')} = {m.request[0]};")
            step_tag = em.report("stepNo")
            condition = (
                " OR ".join(f"({step_tag} = {n})" for n in m.hold)
                if len(m.hold) > 1
                else f"{step_tag} = {m.hold[0]}"
            )
            emit(f"{p}Inside := {condition};")
            release = (
                p
                + "Release"
                + "".join(
                    f" AND ({D}z{k}_iOwner <> {ordinal})"
                    for k, ordinal in descendants(ws.coordination, i, m)
                )
            )
            emit(f"IF NOT {D}bLocked THEN {p}CheckExit := FALSE; END_IF;")
            emit(f"IF {p}Inside OR ({owner} = {j}) THEN {p}CheckExit := TRUE; END_IF;")
            ready.extend(
                ["NOT " + p + "Inside", "NOT " + p + "Request", f"(NOT {p}CheckExit OR {p}Release)"]
            )
            active.append(f"({p}Request OR ({owner} = {j}))")
            trip(f"{p}Inside AND ({owner} <> {j})", "conflict", i, m.station)
            trip(f"({owner} = {j}) AND ({TASK} <> {z}diTask)", "task_changed", i, m.station)
            trip(f"({p}Request OR ({owner} = {j})) AND {CANCEL}", "cancel", i, m.station)
            trip(f"{p}Request AND ({TASK} <= 0)", "invalid_task", i, m.station)
            trip(f"{p}Request AND ({owner} = {j}) AND {z}bEntered", "reentry", i, m.station)
            lines.extend(
                [
                    f"IF {owner} = {j} THEN",
                    f"    IF {p}Inside THEN {z}bEntered := TRUE; END_IF;",
                    f"    IF NOT {p}Request AND NOT {p}Inside THEN",
                    f"        IF {release} THEN",
                    f"            {owner} := 0;",
                    f"            {z}bEntered := FALSE;",
                    "        ELSE",
                    f"            {z}bReleasePending := TRUE;",
                    "        END_IF;",
                    "    END_IF;",
                    "END_IF;",
                ]
            )
        expire = timer(f"stat_release{i}", z + "bReleasePending")
        for j, m in enumerate(r.members, 1):
            p = z + f"m{j}_b"
            trip(f"{expire} AND ({owner} = {j})", "release_timeout", i, m.station)
            lines.extend(
                [
                    f"IF NOT {D}bLocked AND ({owner} = 0) AND {p}Request THEN",
                    f"    {owner} := {j};",
                    f"    {z}diTask := {TASK};",
                    f"    IF {z}diTicket >= 2147483647 THEN {z}diTicket := 1; ELSE {z}diTicket := {z}diTicket + 1; END_IF;",
                    "END_IF;",
                ]
            )
            emit(f"{p}Waiting := {p}Request AND ({owner} <> {j});")
            q = timer(f"stat_wait{i}_{j}", p + "Waiting")
            trip(q, "wait_timeout", i, m.station)
            emit(f"{p}Grant := ({owner} = {j}) AND NOT {z}bEntered AND NOT {D}bLocked;")
    enabled = " OR ".join(active)
    for sid, em in ems.items():
        fault = f"({em.report('stepNo')} = {em.st.fault_step})"
        stop = (
            f" OR ({em.report('stepNo')} = {em.st.stop_step})"
            if em.st.stop_step is not None
            else ""
        )
        trip(f"({enabled}) AND ({fault}{stop} OR {em.report('alarmActive')})", "fault", 0, sid)
        ready.extend([fault, "NOT " + em.report("alarmActive")])
        from .scope import RELATIONS_DB

        ready.extend(
            f'NOT "{RELATIONS_DB}".{sid}_{k}'
            for k, v in em.st.ports.items()
            if v.direction == "out" and v.type == "Bool"
        )
    for i, r in enumerate(ws.coordination.resources, 1):
        for j, _ in enumerate(r.members, 1):
            p = D + f"z{i}_m{j}_b"
            emit(f"{p}Grant := {p}Grant AND NOT {D}bLocked;")
    for condition in ready:
        emit(f"{D}bReadyForReview := {D}bReadyForReview AND {condition};")
    emit(
        f"IF {D}bReadyForReview AND {D}bReview AND NOT {D}bLastReview AND {RESET} AND NOT {D}bLastReset"
    )
    emit(f"    AND NOT {CANCEL} AND NOT {H}Cmd.Start AND ({TASK} = {D}diTripTask)")
    for tag in ("Epoch", "Task", "Station", "Step"):
        typ = "di" if tag in ("Epoch", "Task") else "i"
        target = "diEpoch" if tag == "Epoch" else typ + "Trip" + tag
        emit(f"    AND ({D}{typ}Review{tag} = {D}{target})")
    lines.extend(
        [
            "THEN",
            f"    {D}bLocked := FALSE;",
            f"    {D}bReadyForReview := FALSE;",
            "END_IF;",
            f"{D}bLastReview := {D}bReview;",
            f"{D}bLastReset := {RESET};",
        ]
    )
    return statics, lines
