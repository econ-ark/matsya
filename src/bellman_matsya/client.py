"""The HTTP client of the Matsya service of spec 0.3.

`MatsyaClient` sends each request to one route of the service, with the
user's Matsya token in the `Authorization` header, and returns the service's
JSON answer; `start_job` sends the three requests that keep a job's file in a
session: the session, the entry and the job. Every job names its target, one
of `TARGETS`, the level of the declaration it returns,
which `submit_job` and `start_job` require. A paper is sent as its text, in
Markdown or LaTeX, which `paper=True` marks on either function, and a PDF is
refused with `PDF_REFUSAL` before any request. A job of
architect mode and a turn of conversation mode run on the service after
their routes have answered; `wait_job` and `ask` then ask for their state
until it is final. `job_files` writes an ended job's model folder, and
`report_text` composes the folder's report from the products view of the
job's record, by a program and with no language model;
`write_texts` writes the files of a model folder or of a project folder
and writes no file through a symbolic link. `submit_job` sends a starting
declaration when one is given, the files of a project folder's
`declaration/`. A job or a turn may name a published
configuration by its ID, `configuration_id`, and takes the service's
default otherwise; `export_job` saves a job's full answer as `job.json`;
`publish_configuration` sends a checked configuration folder as a ZIP
archive and `set_default_configuration` changes the default, both for an
administrator.

A job of a session may name `reviewed_through`, the number of the last
session entry its user reviewed, so that the service fixes the job's source
material when it accepts the job and refuses it when the session has
changed since (specification 0.6, unit G1). `submit_prepared` submits such a
job from a prepared-inputs file, which `read_prepared_inputs` reads and
defines, and only to a service whose index answer names the capability
`CAPTURE`; `start_turn` asks a question and returns the turn's identifier at
once, which `turn` and `wait_turn` read later; and `effective_configuration`
reports the service address, the configuration, the session and the
sources of the Matsya token and the personal key, without either secret.

A client may also hold a personal Anthropic key, `anthropic_api_key`, in
addition to the Matsya token and never in its place. It
sends the key in the header `ANTHROPIC_KEY_HEADER` with exactly three
requests, those that can start language-model work: a job submission, a
conversation turn, and a `user` entry that replies to an earlier entry,
which may continue a job. It sends the key only over HTTPS or to a literal
loopback host (`key_destination_allowed`), and refuses such work before its
first request at any other address, unless the environment holds
BELLMAN_MATSYA_ANTHROPIC_KEY_OVER_HTTP=accept (`key_over_http_accepted`,
D-021-4), the operator's testing override. Its requests verify HTTPS certificates
and print no debugging output, whatever the calling process has set; a
request to an `http` address with a loopback host, or to any `http` address
under the override, passes through no proxy;
and a redirect moves neither secret to another scheme, host or port. No
message of the client shows the Matsya token or the key. The module uses
the standard library alone.
"""

from __future__ import annotations

import copy
import hashlib
import http.client
import io
import json
import os
import re
import shlex
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from bellman_matsya.config import (
    ANTHROPIC_KEY_VARIABLE,
    check_anthropic_key,
    selected_anthropic_key,
    setting_sources,
)

# the seconds one request may take: every route answers at once, since a job
# or a turn runs on the service after its route has answered
REQUEST_TIMEOUT = 120
# the states in which a job and a turn have ended, a job the user cancelled
# among them
JOB_FINAL_STATES = (
    "converged",
    "not_converged",
    "needs_input",
    "cancelled",
    "failed",
    "interrupted",
)
TURN_FINAL_STATES = ("finished", "failed", "interrupted")
# the two views of a job's record that `GET /v1/model-iterations/{id}`
# returns: `products`, the default, holds the final products and the
# material of the report, and `full` the record as the job store keeps it
VIEWS = ("products", "full")
# the four targets of a job, the levels of a declaration that a job returns,
# in the order in which each holds the one before it, as `TARGETS` of the
# service's `meaning.py` gives them: one stage file; the
# stage files of one period with its period file; the stage files, the
# period files and the trellis file; and those of a trellis with a methods
# file for each stage the source says how to solve, the calibration, the
# settings and the recipe `spec.yml`
TARGETS = ("stage", "period", "trellis", "recipe")
# the sentence with which the client refuses a PDF before any request, the
# command and the functions alike, since a paper is sent as its text
PDF_REFUSAL = "A paper is sent as Markdown or LaTeX text; convert the PDF first."
# the files of the model folder beside `declaration/`: the
# model prose, the report and the job as the service returned it in the
# products view
ECONOMICS_FILE = "economics.md"
REPORT_FILE = "report.md"
RECORD_FILE = "record.json"
# the folder written with `all_iterates`, and the job in the full view within it
ITERATES_FOLDER = "iterates"
FULL_RECORD_FILE = "iterates/record-full.json"
CHAIN_SCHEMA = "matsya-model-iteration/7"
# the flags with which `job_files` opens each file of the model folder: for
# writing, created or emptied, without following a symbolic link at the
# file's own name (O_NOFOLLOW, which Windows lacks), and on Windows in binary
# mode, so that the newlines are translated once, by `open`, as
# `Path.write_text` translates them
WRITE_FLAGS = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_TRUNC
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_BINARY", 0)
)
# the file `export_job` writes: the job's full answer
EXPORT_FILE = "job.json"
# the capability a service names in its index answer when it fixes a job's
# source material at acceptance (specification 0.6, unit G1)
CAPTURE = "capture_at_acceptance"
# the capability a service names when a job request may carry a
# `delivery_id` (specification 0.6, unit G1)
JOB_DELIVERY = "job_delivery_id"
# the fields of a prepared-inputs file (`read_prepared_inputs`)
PREPARED_FIELDS = (
    "session",
    "reviewed_through",
    "target",
    "starting_declaration",
    "paths",
    "configuration_id",
    "max_cycles",
    "force",
    "formulation",
    "model_key",
    "source_cluster",
)
SESSION_ID = re.compile(r"[0-9a-f]{32}")
# a configuration ID: the SHA-256 digest of a configuration's manifest, 64
# lowercase hexadecimal characters
CONFIGURATION_ID = re.compile(r"[0-9a-f]{64}")
# the most bytes of a published archive, compressed and expanded alike,
# the service's limit
MAX_CONFIGURATION_BYTES = 24 * 1024 * 1024
# the sentence with which the client refuses a configuration ID of another
# form before any request
CONFIGURATION_ID_REFUSAL = "configuration_id must be 64 lowercase hexadecimal characters."
# the writer's note among the files of a writing, and the texts of a note
# that leaves nothing open (`unresolved_note` of the configuration's Matsya
# handler module counts every other note as unresolved)
NOTE_FILE = "note.md"
NOTE_NONE = ("", "none", "none.")
# The headings of older records' reports; current records name the
# comparison of elaborated semantic objects in place of the round trip.
REPORT_HEADINGS = (
    "The job",
    "Status",
    "Cycles and version",
    "What did not match",
    "The round-trip comparison",
    "The writer's note",
    "Questions",
    "Cost",
)
REPORT_TITLE = "Report of the job"
# the fixed sentence of the report when both judges agree on every heading
JUDGES_AGREE = "The judges agree on every heading."
# the header that carries a personal Anthropic key, sent only with a job
# submission, a conversation turn and a `user` entry that names `replies_to`;
# urllib stores it as `Bellman-matsya-anthropic-key`,
# so that header names are compared in lower case
ANTHROPIC_KEY_HEADER = "Bellman-Matsya-Anthropic-Key"
# the request headers that carry a secret, in lower case: the Matsya token
# and the personal key, which a redirect may move to no other origin
CREDENTIAL_HEADERS = frozenset({"authorization", ANTHROPIC_KEY_HEADER.lower()})
# the hosts of an `http` address to which a personal key may be sent, as
# `urllib.parse.urlsplit(address).hostname` gives them, in lower case and
# without IPv6 brackets; they are compared literally and no name is resolved
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")

# the operator's testing override, under which a
# personal key is sent to a plain-HTTP address the client would otherwise refuse
KEY_OVER_HTTP_VARIABLE = "BELLMAN_MATSYA_ANTHROPIC_KEY_OVER_HTTP"
KEY_OVER_HTTP_WARNING = (
    "Warning: BELLMAN_MATSYA_ANTHROPIC_KEY_OVER_HTTP=accept is set, so the personal Anthropic "
    "key is sent unencrypted to {address}."
)
# what replaces each secret in a message the client composes
TOKEN_MASK = "<Matsya token>"
KEY_MASK = "<Anthropic API key>"
# the service's refusal of a reply that would continue a job run with a
# personal key and that carries none, and the sentence
# the client adds to it, which says how a key is supplied (§2.5)
REPLY_NEEDS_KEY = (
    "The job awaiting this reply ran under a personal Anthropic key; send the reply with a "
    "personal Anthropic key"
)
KEY_REMEDY = (
    "Supply one with bellman-matsya configure --set-anthropic-key, BELLMAN_MATSYA_ANTHROPIC_KEY, "
    "or MatsyaClient(..., anthropic_api_key=...)."
)
# the two judges of a job: the record's entry holding each one's reports,
# its name and what it compares (the terminology of 9 October 2026)
JUDGES = (
    (
        "paper_source_check",
        "prose-source-judge",
        "The prose-source-judge compares the model prose with the source material.",
    ),
    (
        "judging",
        "prose-roundtrip-judge",
        "The prose-roundtrip-judge compares the round-trip prose with the model prose.",
    ),
)
BOTH_ORDERS = (
    "Each judge reads the two texts in both orders, and a heading agrees only when both "
    "readings count no omission, addition or contradiction."
)
ORDERS = ("first", "second")
COUNTS = ("omissions", "additions", "contradictions")
CITATIONS_UNSUPPORTED = (
    "Not every block of the last cycle's stage files quotes, in a `# from:` line, a sentence "
    "that occurs in the model prose, or the stage files hold no block."
)
# the names in prose that the report's table of language-model tokens gives
# beside the roles' keys (the names of 9 October 2026); the key of the
# judges serves both of them
ROLE_NAMES = {
    "SourceMaterial_to_BellmanStageProse": "Model-prose-writer",
    "BellmanStageProse_to_BellmanSYMDeclaration": "Prose-to-Bellman-Sym",
    "ElaboratedSemanticObject_to_BellmanStageProse": "Semantics-to-Prose",
    "BellmanStageProse_judge": "prose-source-judge and prose-roundtrip-judge",
}


class MatsyaError(Exception):
    """A request the service refused or did not answer. `status` is the HTTP
    status of the service's answer, or `None` when no answer arrived, and
    `detail` is the service's own message."""

    def __init__(self, message: str, status: int | None = None, detail: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


class AuthenticationError(MatsyaError):
    """The service refused the Matsya token (401): none was sent, or the
    service holds no such Matsya token, or it has been revoked."""


class RateLimitError(MatsyaError):
    """The service refused the request because too many arrived (429);
    `retry_after` is the number of seconds the service asks the client to
    wait, when it names one."""

    def __init__(
        self,
        message: str,
        status: int | None = 429,
        detail: str = "",
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message, status, detail)
        self.retry_after = retry_after


class ServerError(MatsyaError):
    """The service failed or cannot provide the operation (5xx)."""


class ContextTooLargeError(MatsyaError):
    """The request is larger than the service accepts (413)."""


def _origin(url: str) -> str:
    """The scheme and the host, with its port, of an address, in lower case,
    such as `https://matsya.example.org:8443`."""
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}".lower()


class _SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """urllib's handler of redirects, which copies a request's headers, the
    `Authorization` header and the personal-key header among them, to the
    redirected request. A request that carries the Matsya token or the
    personal Anthropic key, its header names compared without regard to
    case, is redirected only to its own scheme, host and port; a redirect
    elsewhere, an HTTPS request to HTTP among them, raises `MatsyaError`
    before any request is sent there. `hidden` replaces
    the two secrets in the message."""

    def __init__(self, hidden: Callable[[str], str]) -> None:
        self.hidden = hidden

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        here, there = _origin(req.full_url), _origin(newurl)
        carried = {name.lower() for name, _ in req.header_items()}
        if carried & CREDENTIAL_HEADERS and there != here:
            fp.close()
            secrets = (
                "the Matsya token and the personal Anthropic key are"
                if ANTHROPIC_KEY_HEADER.lower() in carried
                else "the Matsya token is"
            )
            raise MatsyaError(
                self.hidden(
                    f"The Matsya service at {here} redirected the request to {there}; the "
                    "client follows a redirect only to the same scheme, host and port, so that "
                    f"{secrets} sent nowhere else."
                )
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _scheme_and_host(address: str) -> tuple[str, str | None]:
    """The scheme of an address and its host as `urllib.parse.urlsplit`
    gives it, in lower case and without IPv6 brackets; an address urllib
    cannot read has neither."""
    try:
        parts = urllib.parse.urlsplit(address)
        return parts.scheme.lower(), parts.hostname
    except ValueError:
        return "", None


def key_destination_allowed(address: str) -> bool:
    """Whether a personal Anthropic key may be sent to the service at
    `address`: an `https` address, or an `http` address
    whose host is literally `localhost`, `127.0.0.1` or `::1`, the local
    service or the local end of an encrypted tunnel. No name is resolved,
    so another spelling of a loopback address, such as `127.1`,
    `localhost.` or `127.0.0.2`, is refused."""
    scheme, host = _scheme_and_host(address)
    return scheme == "https" or (scheme == "http" and host in LOOPBACK_HOSTS)


def key_over_http_accepted() -> bool:
    """Whether the environment variable BELLMAN_MATSYA_ANTHROPIC_KEY_OVER_HTTP
    holds exactly `accept`: the operator's
    testing override. `MatsyaClient` reads it once, at construction: its
    `check_key_destination` then raises nothing, so that the caller sends a
    personal key to an address that fails `key_destination_allowed`, and
    prints `KEY_OVER_HTTP_WARNING` once per client, in place of refusing, and
    its opener passes the request through no proxy. The command's orientation
    and `configure --set-anthropic-key` read it when they print. Any other
    value, or none, leaves the refusal in force."""
    return os.environ.get(KEY_OVER_HTTP_VARIABLE) == "accept"


def _key_destination_refusal(address: str) -> str:
    """The sentence with which the client refuses to send a personal key to
    an address that fails `key_destination_allowed`."""
    return (
        "A personal Anthropic key is sent only over HTTPS or to localhost, 127.0.0.1 or ::1, "
        f"and the service address is {address}; use an HTTPS address, or stop selecting the "
        "key: unset BELLMAN_MATSYA_ANTHROPIC_KEY, run bellman-matsya configure "
        "--clear-anthropic-key, or omit anthropic_api_key."
    )


def _build_opener(
    server_url: str, hidden: Callable[[str], str], *, key_over_http: bool = False
) -> urllib.request.OpenerDirector:
    """The opener of a client's requests, built from explicit handlers:
    HTTPS through a context of
    `ssl.create_default_context()`, which requires a valid certificate for
    the host (`verify_mode` `CERT_REQUIRED`, `check_hostname` true), and HTTP
    and HTTPS at debug level 0, so that neither holds whatever the calling
    process has given to `ssl._create_default_https_context` or
    `http.client.HTTPConnection.debuglevel`; the same-origin redirect
    handler; and, for an `http` address whose host is a loopback host, and
    for any `http` address when `key_over_http` is true, which `MatsyaClient`
    sets from `key_over_http_accepted()` at construction (D-021-4),
    `ProxyHandler({})`, so that no proxy named in the environment or in the
    system settings receives any request and a request carrying a key sent
    unencrypted goes to the service address alone. An HTTPS request may pass
    through a proxy, which receives only the encrypted connection."""
    handlers: list[urllib.request.BaseHandler] = [
        urllib.request.HTTPSHandler(context=ssl.create_default_context(), debuglevel=0),
        urllib.request.HTTPHandler(debuglevel=0),
        _SameHostRedirects(hidden),
    ]
    scheme, host = _scheme_and_host(server_url)
    if scheme == "http" and (host in LOOPBACK_HOSTS or key_over_http):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _segment(value: str) -> str:
    """One path segment of a route, such as a job's identifier."""
    return urllib.parse.quote(str(value), safe="")


def _service_message(text: str) -> str:
    """The `detail` of the service's JSON answer to a refused request, or an
    empty text when the answer holds none."""
    try:
        answer = json.loads(text)
    except ValueError:
        return ""
    detail = answer.get("detail") if isinstance(answer, dict) else None
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        return "; ".join(
            str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail
        )
    return ""


def _sentence(text: str) -> str:
    """The text with one full stop at its end."""
    text = text.strip()
    return text if text.endswith((".", "?", "!")) else text + "."


def _plain_name(name: object) -> bool:
    """Whether a name is one part of a path the client writes: a name that
    is not empty, does not begin with a dot and holds no slash, backslash,
    colon or NUL character, so that it names no path outside its folder."""
    return (
        isinstance(name, str)
        and name not in ("", ".", "..")
        and not name.startswith(".")
        and not any(character in name for character in ("/", "\\", ":", "\x00"))
    )


# the name of a stage's methods addition in the stage's folder: `methods.bl`,
# or `methods.<variant>.bl` for a named alternative, the variant in the
# lowercase letters, digits, hyphens and underscores that the service's
# `allowed_declaration_name` admits
ADDITION_NAME = re.compile(r"methods(?:\.[a-z0-9][a-z0-9_-]*)?\.bl")
# a stage's methods file in YAML, with or without its stage's folder and
# with or without a variant, such as `stages/<key>/methods.yml`, which a
# declaration no longer holds
RETIRED_METHODS = re.compile(r"((?:stages/[^/]+/)?)methods(?:\.[a-z0-9][a-z0-9_-]*)?\.ya?ml")


def retired_methods_refusal(name: str, folder: str = "") -> str | None:
    """The sentence that refuses `name` where it names a stage's methods
    file in YAML (`RETIRED_METHODS`) and names the addition that replaces
    it, both paths written under `folder`; `None` for any other name."""
    retired = RETIRED_METHODS.fullmatch(name)
    if retired is None:
        return None
    addition = f"{folder}{retired.group(1) or 'stages/<key>/'}methods.bl"
    return (
        f"{folder}{name} is a methods file in YAML, which a declaration no longer holds; write "
        f"the stage's methods as the addition {addition}."
    )


def _relative_name(name: object) -> str | None:
    """A file name of a record as the path the client writes, or `None` for
    a name it does not write. A name is written when it is a plain name, or
    one of the names with a folder part that a model's declaration holds,
    `calibration/<file>`, `settings/<file>` and the methods addition
    `stages/<key>/methods.bl` or `stages/<key>/methods.<variant>.bl`, each
    part a plain name."""
    if not isinstance(name, str):
        return None
    parts = name.split("/")
    if not all(_plain_name(part) for part in parts):
        return None
    if len(parts) == 1:
        return name
    if len(parts) == 2 and parts[0] in ("calibration", "settings"):
        return name
    if len(parts) == 3 and parts[0] == "stages" and ADDITION_NAME.fullmatch(parts[2]):
        return name
    return None


def is_pdf(name: str | Path, data: bytes) -> bool:
    """Whether a file is a PDF: its name ends in `.pdf` or its first bytes
    are `%PDF-`. The client sends a PDF neither as a job's source nor as an
    entry, and refuses it with `PDF_REFUSAL`."""
    return str(name).lower().endswith(".pdf") or data.startswith(b"%PDF-")


def _check_target(target: object) -> None:
    """Refuse, with `ValueError`, a target that is not one of `TARGETS`, in
    the words of the service's refusal, so that a job whose
    request the service would refuse sends no request."""
    if target not in TARGETS:
        raise ValueError(f"target must be stage, period, trellis or recipe, not {target!r}.")


def _check_configuration_id(configuration_id: object) -> None:
    """Refuse, with `ValueError`, a configuration ID that is not 64
    lowercase hexadecimal characters, which the service would refuse with
    422; `None` names the default and is accepted."""
    if configuration_id is not None and not (
        isinstance(configuration_id, str) and CONFIGURATION_ID.fullmatch(configuration_id)
    ):
        raise ValueError(CONFIGURATION_ID_REFUSAL)


def _check_cluster(model_key: object, source_cluster: object) -> None:
    """Refuse, with `ValueError`, one of `model_key` and `source_cluster`
    without the other, which the service refuses, so that the pair of
    lowercase identifiers is sent together or not at all."""
    if (model_key is None) != (source_cluster is None):
        raise ValueError("model_key and source_cluster are given together or not at all.")


def _check_formulation(formulation: object) -> None:
    """Refuse a blank, non-text or overlong formulation before a session
    receives an entry. A valid value is sent without changing its text."""
    if formulation is not None and (
        not isinstance(formulation, str) or not formulation.strip() or len(formulation) > 500
    ):
        raise ValueError("formulation must be a nonempty description of at most 500 characters.")


def _check_reviewed_through(reviewed_through: object, session: object) -> None:
    """Refuse, with `ValueError`, a `reviewed_through` that is not an integer
    from 1, or one given without a session, which the service refuses
    (specification 0.6, unit G1); `None` is accepted."""
    if reviewed_through is None:
        return
    if type(reviewed_through) is not int or reviewed_through < 1:
        raise ValueError(
            "reviewed_through is the number of the last entry of the session reviewed, an "
            "integer from 1."
        )
    if session is None:
        raise ValueError("reviewed_through names an entry of the job's session; name the session.")


def read_prepared_inputs(path: str | Path) -> dict[str, Any]:
    """Read and check a prepared-inputs file, the exact inputs of one job
    that its user reviewed (specification 0.6, unit G1), and return it.

    The file is one JSON object in UTF-8 whose fields are those of
    `PREPARED_FIELDS`:

    - `session`, required: the identifier of the session the job is
      submitted from, 32 lowercase hexadecimal characters;
    - `reviewed_through`, required: the number of the last entry of the
      session the user reviewed, an integer from 1;
    - `target`, required: `stage`, `period`, `trellis` or `recipe`;
    - `starting_declaration`, optional: the files the job's first cycle
      starts from, as the mapping `MatsyaClient.submit_job` accepts, each
      file's text under the name the service reads, such as `example.bl`;
    - `paths`, optional, only with `starting_declaration` and with the same
      names: each file's path in the model folder, such as
      `declaration/stages/example/example.bl`, which the client reports and
      never sends;
    - `configuration_id`, `max_cycles`, `force`, `formulation`, and
      `model_key` with `source_cluster`, optional: sent as `submit_job`
      sends them.

    A file that is not such an object, a missing or malformed field, and a
    field of another name raise `ValueError` with a sentence naming the
    field; a file that cannot be read raises `OSError`."""
    path = Path(path)
    try:
        held = json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError(f"{path} is not JSON in UTF-8.") from None
    if not isinstance(held, dict):
        raise ValueError(f"{path} holds no JSON object.")
    unknown = sorted(set(held) - set(PREPARED_FIELDS))
    if unknown:
        raise ValueError(f"{path} holds the field {unknown[0]}, which a prepared-inputs file does not hold.")
    for name in ("session", "reviewed_through", "target"):
        if name not in held:
            raise ValueError(f"{path} names no {name}.")
    if not isinstance(held["session"], str) or not SESSION_ID.fullmatch(held["session"]):
        raise ValueError(f"{path} names no session: session is 32 lowercase hexadecimal characters.")
    _check_reviewed_through(held["reviewed_through"], held["session"])
    _check_target(held["target"])
    files = held.get("starting_declaration")
    if "starting_declaration" in held and (
        not isinstance(files, dict)
        or not files
        or not all(isinstance(name, str) and isinstance(text, str) for name, text in files.items())
    ):
        raise ValueError(f"{path}: starting_declaration maps each file's name to its text.")
    paths = held.get("paths")
    if "paths" in held and (
        files is None
        or not isinstance(paths, dict)
        or set(paths) != set(files)
        or not all(isinstance(value, str) and value for value in paths.values())
    ):
        raise ValueError(f"{path}: paths names the path of each file of starting_declaration.")
    _check_configuration_id(held.get("configuration_id"))
    _check_cluster(held.get("model_key"), held.get("source_cluster"))
    _check_formulation(held.get("formulation"))
    cycles = held.get("max_cycles")
    if "max_cycles" in held and (type(cycles) is not int or cycles < 1):
        raise ValueError(f"{path}: max_cycles is a positive integer.")
    if "force" in held and type(held["force"]) is not bool:
        raise ValueError(f"{path}: force is true or false.")
    return held


def effective_configuration(
    client: "MatsyaClient",
    session: str | None = None,
    session_source: str | None = None,
    configuration_id: str | None = None,
) -> dict[str, Any]:
    """The configuration new work of `client` would run under, as the user's
    configuration and environment select it (specification 0.6, unit G1):
    `server` and `server_source`, `token_source` (`setting_sources`), the
    configuration ID with its version and `configuration_source`, `named`
    for `configuration_id` or `the service's default`, which `GET
    /v1/index` gives with the service's version and capabilities; `session`
    with `session_source`, as the caller gives them; and `key_source`, the
    variable BELLMAN_MATSYA_ANTHROPIC_KEY or the key file's path for a
    personal key the client holds, else `None`, with `credential`: `client`
    for a key the client sends to this address; `refused` for a key it does
    not send there, an address that fails `key_destination_allowed` without
    the operator's override, so that new work is refused before any
    request; and `service` without a key. It holds neither the Matsya token
    nor the key. One request is sent, for the index, which carries no key;
    a malformed `configuration_id` raises `ValueError` before it."""
    _check_configuration_id(configuration_id)
    sources = setting_sources()
    _, key_source = selected_anthropic_key()
    if key_source == "environment":
        key_source = ANTHROPIC_KEY_VARIABLE
    index = client.index()
    capabilities = index.get("capabilities")
    return {
        "server": client._hidden(client.server_url),
        "server_source": sources["server"],
        "token_source": sources["token"],
        "configuration_id": configuration_id or index.get("configuration_id"),
        "configuration_version": None if configuration_id else index.get("configuration_version"),
        "configuration_source": "named" if configuration_id else "the service's default",
        "session": session,
        "session_source": session_source if session is not None else None,
        "key_source": (key_source or "anthropic_api_key") if client.holds_personal_key else None,
        "credential": (
            "service"
            if not client.holds_personal_key
            else "client"
            if key_destination_allowed(client.server_url) or client._key_over_http
            else "refused"
        ),
        "service_version": index.get("service_version"),
        "capabilities": list(capabilities) if isinstance(capabilities, list) else [],
    }


def configuration_archive(folder: str | Path) -> bytes:
    """The ZIP archive `publish_configuration` sends: every file of the
    folder by its path relative to the folder, a `__pycache__` folder left
    out as the configuration check leaves it out. A folder that is not a
    folder, a symbolic link within it, whose target may lie outside the
    checked folder, and an archive beyond `MAX_CONFIGURATION_BYTES` are
    refused with `ValueError` before any request."""
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder.")
    held = io.BytesIO()
    size = 0
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            relative = path.relative_to(folder)
            if "__pycache__" in relative.parts:
                continue
            if path.is_symlink():
                raise ValueError(
                    f"{path} is a symbolic link; a published configuration holds no link."
                )
            if path.is_file():
                size += path.stat().st_size
                if size > MAX_CONFIGURATION_BYTES:
                    raise ValueError(
                        f"The configuration is larger than the service accepts "
                        f"({MAX_CONFIGURATION_BYTES} bytes)."
                    )
                archive.write(path, relative.as_posix())
    data = held.getvalue()
    if len(data) > MAX_CONFIGURATION_BYTES:
        raise ValueError(
            f"The configuration is larger than the service accepts ({MAX_CONFIGURATION_BYTES} bytes)."
        )
    return data


def last_cycle_files(record: dict[str, Any]) -> dict[str, str]:
    """The files of a job's last cycle, by file name, from the products view
    of its record (`last_cycle.files`): the files of the
    job's target, the stage files and, for a period, a trellis or a recipe,
    the period and trellis files and a recipe's methods, calibration and
    settings files and `spec.yml`, with the writer's note;
    an empty mapping when the record holds no cycle or the last cycle
    stopped before its writing."""
    last = record.get("last_cycle")
    files = last.get("files") if isinstance(last, dict) else None
    return dict(files) if isinstance(files, dict) else {}


def available_writing_files(record: dict[str, Any]) -> dict[str, str]:
    """Files the service makes available from its latest nonempty writing.

    An older service has no `available_writing` field and supplies the last
    cycle's files instead. A present field with no writing does not fall back
    to an unrelated last-cycle value.
    """
    if "available_writing" not in record:
        return last_cycle_files(record)
    writing = record["available_writing"]
    files = writing.get("files") if isinstance(writing, dict) else None
    return dict(files) if isinstance(files, dict) else {}


def _chain_record(record: dict[str, Any]) -> bool:
    """Whether the record uses one initial writing followed by adjacent iterations."""
    return record.get("schema") == CHAIN_SCHEMA or "initial_writing" in record


def _available_description(record: dict[str, Any]) -> str | None:
    """The prose from which the latest available declaration was written."""
    original = record.get("description")
    if not _chain_record(record):
        return original if isinstance(original, str) else None
    available = record.get("available_writing")
    if not isinstance(available, dict):
        if not available_writing_files(record) and isinstance(original, str):
            return original
        return None
    paired = available.get("description")
    if isinstance(paired, str):
        return paired
    cycle = available.get("cycle")
    if type(cycle) is int and cycle == 0:
        return original if isinstance(original, str) else None
    cycles = record.get("cycles")
    if (
        type(cycle) is int
        and cycle > 0
        and isinstance(cycles, list)
        and cycle <= len(cycles)
    ):
        held = cycles[cycle - 1]
        prose = held.get("prose_writing") if isinstance(held, dict) else None
        if isinstance(prose, dict) and isinstance(prose.get("description"), str):
            return prose["description"]
    return None


def _open_note(files: dict[str, Any]) -> str | None:
    """The text of the writer's note among a writing's files when it leaves
    something open, that is, when it is neither empty nor `none`, else
    `None`."""
    note = files.get(NOTE_FILE)
    if isinstance(note, str) and note.strip().casefold() not in NOTE_NONE:
        return note
    return None


# ---------------------------------------------------------------------------
# the report of an ended job


def _code(value: object) -> str:
    """A value of the record as a Markdown code span: a text of one line as
    it stands, and any other value in JSON."""
    if isinstance(value, str) and "\n" not in value:
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False)
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _item(prefix: str, text: str) -> list[str]:
    """A list item of the report: the text after the prefix, its further
    lines indented under the first."""
    lines = text.splitlines() or [""]
    return [prefix + lines[0]] + [" " * len(prefix) + line for line in lines[1:]]


def _role_text(role: str) -> str:
    """A role by its name in prose and its key, or by its key alone."""
    return f"{ROLE_NAMES[role]} (`{role}`)" if role in ROLE_NAMES else f"`{role}`"


def _label_line(job: dict[str, Any], label: object) -> str:
    """The content of the report's first heading: the text of the job's
    label, which names the job's target, the job's
    identifier and its session's, such as "model · stage · version 1 · job
    1 · converged (<job>), session <session>"."""
    text = label.get("text") if isinstance(label, dict) else None
    if not isinstance(text, str) or not text.strip():
        text = str(job.get("state"))
    session = job.get("session")
    return f"{text} ({job.get('id')}), " + (f"session {session}" if session else "no session")


def _status_sentence(job: dict[str, Any], record: dict[str, Any]) -> str:
    """The content of the report's second heading: the status and the
    reason in one sentence; for a job that holds no record, its state and
    its error code, or that it has not ended."""
    if not record:
        state, error = job.get("state"), job.get("error")
        if state not in JOB_FINAL_STATES:
            return f"The job has not ended; its state is {state}."
        if error:
            return f"The job ended {state}, with the error {error}."
        return f"The job ended {state}."
    status = record.get("status") or job.get("state")
    reason = record.get("reason")
    if status == "failed" and reason:
        # the reason of a failed record is the job's failure code
        return f"The job failed with the code {reason}."
    if reason:
        return f"The job ended {status}, with the reason {reason}."
    return f"The job ended {status}."


def _cycles_lines(job: dict[str, Any], record: dict[str, Any], label: object) -> list[str]:
    """The number of iterations run and the version of the session's text."""
    cycles = record.get("cycles_run")
    successive = _chain_record(record)
    if type(cycles) is not int:
        ran = (
            "The record does not state the number of iterations run."
            if successive
            else "The record does not state the number of cycles run."
        )
    elif cycles == 0:
        ran = "The job ran no numbered iteration." if successive else "The job ran no cycle."
    else:
        ran = (
            f"The job ran {cycles} numbered iteration{'s' if cycles > 1 else ''}."
            if successive
            else f"The job ran {cycles} cycle{'s' if cycles > 1 else ''}."
        )
    version = job.get("revision")
    if version is None and isinstance(label, dict):
        version = label.get("revision")
    if not job.get("session"):
        built = "The job has no session, so its text has no version."
    elif version is None:
        built = "The record does not state the version of the session's text."
    else:
        built = f"It was built from version {version} of the session's text."
    lines = [f"{ran} {built}"]
    available = record.get("available_writing")
    writing_cycle = available.get("cycle") if isinstance(available, dict) else None
    if (
        type(cycles) is int
        and type(writing_cycle) is int
        and writing_cycle < cycles
        and available_writing_files(record)
    ):
        source = "the initial writing" if successive and writing_cycle == 0 else (
            f"iteration {writing_cycle}" if successive else f"cycle {writing_cycle}"
        )
        final = "iteration" if successive else "cycle"
        lines.append(
            f"The declaration files come from {source}; the final {final} produced no files."
        )
    return lines


def _judge_lines(name: str, check: object) -> list[str]:
    """One judge's reports: that the record holds none, that the judge
    agrees on every heading, or each heading on which a reading disagrees,
    with its counts in both orders of the texts and its quoted sentences."""
    if not isinstance(check, dict) or not isinstance(check.get("reports"), list):
        return [f"The record holds no report of the {name}."]
    unavailable = check.get("unavailable")
    if isinstance(unavailable, dict):
        reason = unavailable.get("reason")
        lines = [f"The {name} could not complete its report ({_code(reason)})."]
        reports = check["reports"]
        if reports:
            lines.append(
                f"It completed {len(reports)} of the two text orders before that failure."
            )
        return lines
    if check.get("agrees") is True:
        return [f"The {name} agrees on every heading."]
    reports = [report for report in check["reports"] if isinstance(report, dict)]
    lines: list[str] = []
    for position, report in enumerate(reports):
        form = report.get("form")
        if isinstance(form, dict) and form.get("passed") is False:
            order = ORDERS[position] if position < len(ORDERS) else str(position + 1)
            lines += [
                f"In the {order} order of the two texts, the {name} rejected the form of the "
                "prose.",
                "",
            ]
    # the headings in the order the readings hold them, and those on which a
    # reading disagrees
    held: list[str] = []
    for report in reports:
        items = report.get("items")
        for heading in items if isinstance(items, dict) else ():
            if heading not in held:
                held.append(heading)
    headings = [
        heading
        for heading in held
        if any(
            isinstance(report.get("items"), dict)
            and isinstance(report["items"].get(heading), dict)
            and report["items"][heading].get("agrees") is False
            for report in reports
        )
    ]
    for heading in headings:
        lines += [
            f"#### {heading}",
            "",
            "| Order of the texts | Omissions | Additions | Contradictions |",
            "|---|---|---|---|",
        ]
        quotes: list[str] = []
        for position, report in enumerate(reports):
            items = report.get("items")
            item = items.get(heading) if isinstance(items, dict) else None
            if not isinstance(item, dict):
                continue
            order = ORDERS[position] if position < len(ORDERS) else str(position + 1)
            counts = " | ".join(str(item.get(count, "")) for count in COUNTS)
            lines.append(f"| {order} | {counts} |")
            for quote in item.get("quotes") or []:
                if isinstance(quote, str) and quote not in quotes:
                    quotes.append(quote)
        lines.append("")
        if quotes:
            lines += ["The quoted sentences:", ""]
            for quote in quotes:
                lines += _item("- ", f'"{quote}"')
            lines.append("")
    if not lines:
        lines = [
            f"The record marks the {name} as disagreeing and names no heading on which it "
            "disagrees."
        ]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _mismatch_lines(record: dict[str, Any]) -> list[str]:
    """The section What did not match: the fixed sentence when both judges
    agree, else one subsection per judge; then the form check of the model
    prose when it failed, and the quotations of the stage files when the
    last cycle's `citations_supported` is false, that is, when a block
    quotes a sentence that does not occur in the model prose, quotes none,
    or the stage files hold no block."""
    last = record.get("last_cycle") if isinstance(record.get("last_cycle"), dict) else {}
    checks = {
        "paper_source_check": record.get("paper_source_check"),
        "judging": last.get("judging"),
    }
    verdicts = [
        check.get("agrees") if isinstance(check, dict) else None for check in checks.values()
    ]
    if all(verdict is True for verdict in verdicts):
        lines = [JUDGES_AGREE]
    else:
        lines = [BOTH_ORDERS, ""] if False in verdicts else []
        for entry, name, compares in JUDGES:
            if entry == "judging" and _chain_record(record):
                compares = (
                    "The prose-roundtrip-judge compares the prepared model prose with the "
                    "prose written from the preceding elaborated semantic object."
                )
            lines += [f"### The {name}", "", compares, "", *_judge_lines(name, checks[entry]), ""]
        lines.pop()
    form = record.get("paper_form_check")
    if isinstance(form, dict) and form.get("passed") is False:
        lines += [
            "",
            "### The form of the model prose",
            "",
            "The form check of the model prose found:",
            "",
        ]
        for finding in form.get("findings") or []:
            lines += _item("- ", str(finding))
    if last.get("citations_supported") is False:
        lines += ["", "### The quotations of the stage files", "", CITATIONS_UNSUPPORTED]
    return lines


def _comparison_lines(record: dict[str, Any]) -> list[str]:
    """The last adjacent comparison, with older round-trip wording preserved."""
    last = record.get("last_cycle")
    comparison = last.get("comparison") if isinstance(last, dict) else None
    if _chain_record(record):
        completed = record.get("last_completed_comparison")
        if isinstance(completed, dict):
            comparison = completed
            left = completed.get("left_cycle")
            right = completed.get("right_cycle")
        else:
            right = record.get("cycles_run")
            left = right - 1 if type(right) is int and right > 0 else None
        if type(left) is int and type(right) is int and right == left + 1:
            pair = (
                "the initial writing and iteration 1"
                if left == 0
                else f"iterations {left} and {right}"
            )
            subject = f"The elaborated semantic objects from {pair}"
        else:
            subject = "The elaborated semantic objects of the last completed iteration"
        if not isinstance(comparison, dict) or comparison.get("equal") not in (
            True,
            False,
        ):
            return ["The record holds no comparison of adjacent elaborated semantic objects."]
        cycles_run = record.get("cycles_run")
        later_uncompared = (
            [f"Iteration {cycles_run} ended before its adjacent comparison."]
            if type(right) is int and type(cycles_run) is int and cycles_run > right
            else []
        )
        if comparison["equal"] is True:
            return [f"{subject} are equivalent.", *later_uncompared]
        lines = [f"{subject} differ.", *later_uncompared, ""]
        difference = comparison.get("first_difference")
        if not isinstance(difference, dict) or not difference:
            return lines + ["The record names no first difference."]
        if "left" in difference or "right" in difference:
            lines.append(
                "The first difference compares `left`, the previous elaborated semantic object, "
                "with `right`, the current elaborated semantic object:"
            )
        else:
            lines.append("The first difference the comparison names:")
        lines.append("")
        lines.extend(f"- {key}: {_code(value)}" for key, value in difference.items())
        return lines
    if not isinstance(comparison, dict):
        return ["The record holds no round-trip comparison."]
    if comparison.get("equal") is True:
        return ["The round-trip stage files equal the written ones."]
    if comparison.get("equal") is not False:
        return ["The record holds no verdict of the round-trip comparison."]
    lines = ["The round-trip stage files do not equal the written ones.", ""]
    difference = comparison.get("first_difference")
    if not isinstance(difference, dict) or not difference:
        return lines + ["The record names no first difference."]
    if "left" in difference or "right" in difference:
        lines.append(
            "The first difference the comparison names, in which `left` is read from the written "
            "stage files and `right` from the round-trip ones:"
        )
    else:
        lines.append("The first difference the comparison names:")
    lines.append("")
    for key, value in difference.items():
        lines.append(f"- {key}: {_code(value)}")
    return lines


def _note_lines(record: dict[str, Any]) -> list[str] | None:
    """The section The writer's note, when the record holds a note that
    leaves something open: the note's text quoted, or the fixed sentence
    that the record marks the note unresolved and holds no text of it;
    `None` when the record holds no such note."""
    last = record.get("last_cycle") if isinstance(record.get("last_cycle"), dict) else {}
    if _chain_record(record):
        files = available_writing_files(record)
    else:
        files = last.get("files") if isinstance(last.get("files"), dict) else {}
    note = _open_note(files)
    if note is not None:
        return [f"> {line}".rstrip() for line in note.rstrip("\n").splitlines()]
    if last.get("unresolved_note") is True:
        return [
            "The record marks the writer's note as unresolved, and the products hold no text of it."
        ]
    return None


def _cost_lines(record: dict[str, Any]) -> list[str]:
    """The section Cost: the language-model tokens charged to each role
    that made a call or was charged, and to the job, with the number of
    calls; and the refusal at a ceiling, when one ended the job."""
    usage = record.get("usage") if isinstance(record.get("usage"), dict) else {}
    charged = usage.get("charged")
    total = charged.get("job") if isinstance(charged, dict) else None
    if not isinstance(total, dict):
        lines = ["The record holds no account of the language-model tokens charged."]
    else:
        roles = charged.get("roles") if isinstance(charged.get("roles"), dict) else {}
        calls = usage.get("calls_by_role") if isinstance(usage.get("calls_by_role"), dict) else {}
        columns = list(total)
        names = " | ".join(column.replace("_", " ").capitalize() for column in columns)
        lines = [
            "The language-model tokens charged, by role and for the job:",
            "",
            f"| Role | Calls | {names} |",
            "|---|---|" + "---|" * len(columns),
        ]
        for role, held in roles.items():
            held = held if isinstance(held, dict) else {}
            made = calls.get(role, 0)
            if not made and not any(held.get(column) for column in columns):
                continue
            lines.append(
                f"| {_role_text(role)} | {made} | "
                + " | ".join(str(held.get(column, 0)) for column in columns)
                + " |"
            )
        made = sum(count for count in calls.values() if type(count) is int)
        charged_to_job = " | ".join(str(total.get(column)) for column in columns)
        lines.append(f"| The job | {made} | {charged_to_job} |")
    refusal = usage.get("refusal")
    if isinstance(refusal, dict):
        lines += [
            "",
            f"A language-model token ceiling refused call {refusal.get('call')}, of the role "
            f"{_code(refusal.get('role'))}, under the condition {_code(refusal.get('condition'))}: "
            f"{refusal.get('charged')} tokens were charged, the call would have added "
            f"{refusal.get('would_add')}, and the ceiling is {refusal.get('ceiling')}.",
        ]
    return lines


def _report_sections(
    products_view: dict[str, Any], label: dict[str, Any] | None = None
) -> list[tuple[str, list[str]]]:
    """The report's sections in order, with optional note and questions."""
    record = products_view.get("result")
    record = record if isinstance(record, dict) else {}
    label = products_view.get("label") if label is None else label
    status_lines = [_status_sentence(products_view, record)]
    if record.get("status") != "converged" and available_writing_files(record):
        status_lines.append(
            "The returned declaration files are provisional; the job did not establish convergence."
        )
    comparison_heading = (
        "Comparison of elaborated semantic objects" if _chain_record(record)
        else "The round-trip comparison"
    )
    iteration_heading = "Iterations and version" if _chain_record(record) else "Cycles and version"
    sections = [
        ("The job", [_label_line(products_view, label)]),
        ("Status", status_lines),
        (iteration_heading, _cycles_lines(products_view, record, label)),
        ("What did not match", _mismatch_lines(record)),
        (comparison_heading, _comparison_lines(record)),
    ]
    note = _note_lines(record)
    if note is not None:
        sections.append(("The writer's note", note))
    questions = [held for held in record.get("questions") or [] if isinstance(held, str)]
    if questions:
        numbered: list[str] = []
        for number, question in enumerate(questions, 1):
            numbered += _item(f"{number}. ", question)
        sections.append(("Questions", numbered))
    sections.append(("Cost", _cost_lines(record)))
    return sections


def report_text(products_view: dict[str, Any], label: dict[str, Any] | None = None) -> str:
    """The report of an ended job, `report.md` of its model folder,
    composed by a program and with no language model.

    `products_view` is the job as `GET /v1/model-iterations/{id}` returns
    it in the products view, the default, and as `record.json` holds it: its
    identifier, its session, its revision, its label and, under `result`,
    the products view of its record. `label` is the job's label,
    `{"model", "target", "revision", "number", "state",
    "overtaken", "text"}`; by default the label `products_view` holds.

    The report's headings stand in this order: The job, the label's text,
    which names the job's target, with the identifiers of the job and of
    its session; Status, the status and the reason in one sentence; Cycles
    and version; What did not match, the sentence "The judges agree on
    every heading." when both judges agree, else one subsection per judge
    with the headings on which it disagrees, each with its counts in the
    two orders of the texts and its quoted sentences; The round-trip
    comparison, equal or not, with the first difference; The writer's
    note, when the record holds one that leaves something open; Questions,
    when the record holds questions; and Cost, the language-model tokens
    charged by role and in total. Every sentence is the record's content or
    a fixed sentence of this module.
    """
    lines = [f"# {REPORT_TITLE}"]
    for heading, body in _report_sections(products_view, label):
        lines += ["", f"## {heading}", "", *body]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# the model folder of an ended job


def _json_text(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def _ending(text: str) -> str:
    """The text with one line break at its end."""
    return text if text.endswith("\n") else text + "\n"


def _front_value(value: object) -> str:
    """A value of the front matter in YAML: `null`, an integer, or a text in
    double quotes, which YAML reads as JSON writes it."""
    if value is None:
        return "null"
    if type(value) is int:
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _ended_on(job: dict[str, Any]) -> str:
    """The date on which the job ended, from its `updated_at`, the time of
    its last change, or today's date in UTC when the job holds none."""
    held = job.get("updated_at")
    if isinstance(held, str) and re.match(r"\d{4}-\d{2}-\d{2}", held):
        return held[:10]
    return datetime.now(timezone.utc).date().isoformat()


def _economics_text(job: dict[str, Any], description: str) -> str:
    """`economics.md`: the model prose after a front matter naming the job,
    its label, its session, the version of the session's text it was built
    from and the date it ended."""
    label = job.get("label") if isinstance(job.get("label"), dict) else {}
    version = job.get("revision", label.get("revision"))
    fields = (
        ("job", job.get("id")),
        ("label", label.get("text")),
        ("session", job.get("session")),
        ("version", version),
    )
    lines = ["---", *(f"{key}: {_front_value(value)}" for key, value in fields)]
    lines += [f"date: {_ended_on(job)}", "---"]
    return "\n".join(lines) + "\n\n" + _ending(description)


def _declaration_path(name: str) -> str:
    """The path in the model folder of one file of the products, placed by
    its name: a stage file `<key>.bl` under `declaration/stages/<key>/`; and
    every other file of the job's target, `period.yml` or
    `period.<name>.yml`, `trellis.yml`, the recipe `spec.yml`,
    `calibration/<file>`, `settings/<file>` and the methods addition
    `stages/<key>/methods.bl` or `stages/<key>/methods.<variant>.bl` among
    them, under `declaration/` by its name, which places an addition beside
    its stage file. The note is placed by `_folder_texts`."""
    if "/" not in name and name.endswith(".bl"):
        return f"declaration/stages/{name[:-3]}/{name}"
    return f"declaration/{name}"


def _checked_files(files: object, job_id: str, where: str) -> dict[str, str]:
    """The files of a writing by the paths the client writes, each name
    checked by `_relative_name`; a methods file in YAML
    (`retired_methods_refusal`), a name the client does not write or a file
    without text raises `MatsyaError`."""
    checked: dict[str, str] = {}
    for name, text in (files.items() if isinstance(files, dict) else ()):
        retired = retired_methods_refusal(name) if isinstance(name, str) else None
        if retired is not None:
            raise MatsyaError(f"The record of job {job_id} names a file in {where}: {retired}")
        relative = _relative_name(name)
        if relative is None:
            raise MatsyaError(
                f"The record of job {job_id} names a file {name!r} in {where} that the client "
                "does not write: a name must be a plain name, with no folder part and not "
                "beginning with a dot, or calibration/<file>, settings/<file>, "
                "stages/<key>/methods.bl or stages/<key>/methods.<variant>.bl."
            )
        if not isinstance(text, str):
            raise MatsyaError(
                f"The record of job {job_id} holds no text for the file {name!r} in {where}."
            )
        checked[relative] = text
    return checked


def _folder_texts(job: dict[str, Any]) -> dict[str, str]:
    """The model folder of an ended job from the job in the products view,
    by path within the folder: `economics.md` when the
    record holds model prose, `report.md`, the latest available writing's
    files, which are the files of the job's target, under
    `declaration/`, the writer's note when it leaves something open beside a
    single stage as `declaration/stages/<key>/<key>.md` and otherwise as
    `declaration/notes.md`, and `record.json`."""
    job_id = str(job.get("id"))
    record = job["result"]
    texts: dict[str, str] = {}
    description = _available_description(record)
    if isinstance(description, str) and description.strip():
        texts[ECONOMICS_FILE] = _economics_text(job, description)
    texts[REPORT_FILE] = report_text(job)
    where = "the available writing" if "available_writing" in record else "the last cycle's writing"
    files = _checked_files(available_writing_files(record), job_id, where)
    keys = [name[:-3] for name in files if "/" not in name and name.endswith(".bl")]
    for name, text in files.items():
        if name == NOTE_FILE:
            if _open_note(files) is None:
                continue
            if len(keys) == 1:
                path = f"declaration/stages/{keys[0]}/{keys[0]}.md"
            else:
                path = "declaration/notes.md"
        else:
            path = _declaration_path(name)
        texts[path] = text
    texts[RECORD_FILE] = _json_text(job)
    return texts


def _cycle_rest(cycle: dict[str, Any]) -> dict[str, Any]:
    """A cycle's record without texts also written as separate files."""
    rest = copy.deepcopy(cycle)
    texts = (("writing", "files"), ("prose_writing", "description"), ("reconstruction", "files"))
    for step, entry in texts:
        if isinstance(rest.get(step), dict):
            rest[step].pop(entry, None)
    return rest


def _iterate_texts(full: dict[str, Any]) -> dict[str, str]:
    """Write each declaration with the prose from which it was written.

    In the current record, `initial/` holds the first writing from the
    prepared prose and `cycle-n/` holds one later writing from its own
    `model-prose.md`. Older records retain their original round-trip layout.
    The complete record is always `iterates/record-full.json`.
    """
    job_id = str(full.get("id"))
    record = full.get("result") if isinstance(full.get("result"), dict) else {}
    description = record.get("description")
    cycles = record.get("cycles") if isinstance(record.get("cycles"), list) else []
    texts: dict[str, str] = {}
    if _chain_record(record):
        initial = record.get("initial_writing")
        initial = initial if isinstance(initial, dict) else {}
        initial_files = _checked_files(initial.get("files"), job_id, "the initial writing")
        for name, held in initial_files.items():
            texts[f"{ITERATES_FOLDER}/initial/{name}"] = held
        if isinstance(description, str) and description.strip():
            texts[f"{ITERATES_FOLDER}/initial/model-prose.md"] = _ending(description)
        if initial:
            initial_rest = copy.deepcopy(initial)
            initial_rest.pop("files", None)
            texts[f"{ITERATES_FOLDER}/initial/initial.json"] = _json_text(initial_rest)
        for number, cycle in enumerate(cycles, 1):
            if not isinstance(cycle, dict):
                continue
            folder = f"{ITERATES_FOLDER}/cycle-{number}"
            prose = cycle.get("prose_writing")
            if isinstance(prose, dict) and isinstance(prose.get("description"), str):
                texts[f"{folder}/model-prose.md"] = _ending(prose["description"])
            writing = cycle.get("writing") if isinstance(cycle.get("writing"), dict) else {}
            written = _checked_files(
                writing.get("files"), job_id, f"the writing of cycle {number}"
            )
            for name, held in written.items():
                texts[f"{folder}/{name}"] = held
            texts[f"{folder}/cycle.json"] = _json_text(_cycle_rest(cycle))
        texts[FULL_RECORD_FILE] = _json_text(full)
        return texts
    for number, cycle in enumerate(cycles, 1):
        if not isinstance(cycle, dict):
            continue
        folder = f"{ITERATES_FOLDER}/cycle-{number}"
        writing = cycle.get("writing") if isinstance(cycle.get("writing"), dict) else {}
        written = _checked_files(writing.get("files"), job_id, f"the writing of cycle {number}")
        for name, text in written.items():
            texts[f"{folder}/{name}"] = text
        if isinstance(description, str) and description.strip():
            texts[f"{folder}/model-prose.md"] = _ending(description)
        prose = cycle.get("prose_writing")
        if isinstance(prose, dict) and isinstance(prose.get("description"), str):
            texts[f"{folder}/round-trip-prose.md"] = _ending(prose["description"])
        rebuilt = cycle.get("reconstruction")
        rebuilt = rebuilt if isinstance(rebuilt, dict) else {}
        round_trip = _checked_files(
            rebuilt.get("files"), job_id, f"the reconstruction of cycle {number}"
        )
        for name, text in round_trip.items():
            texts[f"{folder}/round-trip/{name}"] = text
        texts[f"{folder}/cycle.json"] = _json_text(_cycle_rest(cycle))
    texts[FULL_RECORD_FILE] = _json_text(full)
    return texts


def _check_paths(paths: list[str], job_id: str) -> None:
    """Refuse two files the client would write at one path, compared
    without regard to case, and a file whose path is a folder of another."""
    held: dict[str, str] = {}
    for path in paths:
        if path.casefold() in held:
            raise MatsyaError(
                f"The record of job {job_id} names two files that the client would write as {path}."
            )
        held[path.casefold()] = path
    for path in paths:
        parts = path.split("/")
        for end in range(1, len(parts)):
            folder = "/".join(parts[:end]).casefold()
            if folder in held:
                raise MatsyaError(
                    f"The record of job {job_id} names a file {held[folder]} and a folder of the "
                    "same name."
                )


def check_folder(folder: str | Path, overwrite: bool = False) -> None:
    """Refuse a folder that `job_files` may not write into: a file, or a
    folder that holds anything when `overwrite` is false. `FileExistsError`
    states why; nothing is written."""
    folder = Path(folder)
    if folder.exists() and not folder.is_dir():
        raise FileExistsError(f"{folder} is a file; name a new or empty folder.")
    if not overwrite and folder.is_dir() and any(folder.iterdir()):
        raise FileExistsError(
            f"{folder} is not empty; name a new or empty folder, or write into it with --overwrite "
            "(overwrite=True in Python), which replaces the files of the same names and leaves the "
            "others."
        )


def _check_targets(folder: Path, paths: list[str]) -> None:
    """Refuse, before anything is written into an existing folder, a path
    that is a folder there or that passes through a file there, and a path
    that is, or passes through, a symbolic link within the folder, whose
    target may lie outside it; every path written resolves within the
    folder."""
    inside = folder.resolve()
    for relative in paths:
        target = folder / relative
        parts = Path(relative).parts
        for end in range(1, len(parts) + 1):
            component = folder.joinpath(*parts[:end])
            if component.is_symlink():
                raise FileExistsError(
                    f"{component} is a symbolic link; the model folder writes no file through a "
                    f"symbolic link, whose target may lie outside {folder}."
                )
        if not target.resolve().is_relative_to(inside):
            raise FileExistsError(f"{target} resolves outside {folder}; nothing is written there.")
        if target.is_dir():
            raise FileExistsError(f"{target} is a folder; the model folder writes a file there.")
        for parent in list(target.parents)[: len(Path(relative).parts) - 1]:
            if parent.exists() and not parent.is_dir():
                raise FileExistsError(
                    f"{parent} is a file; the model folder writes a folder there."
                )


def write_texts(folder: str | Path, texts: dict[str, str]) -> list[Path]:
    """Write each text of `texts` at its path within `folder`, creating the
    folder and its sub-folders as needed, and return the paths written, in
    the order of `texts`.

    Every path is checked before anything is written (`_check_targets`): a
    path that is, or passes through, a symbolic link within the folder, one
    that resolves outside it, one that is a folder and one that passes
    through a file are refused with `FileExistsError`. Each file is opened
    without following a symbolic link at its own name (`O_NOFOLLOW`, which
    Windows lacks), so that a link put there after the check is refused in
    the same way; the files before it are then already written. `job_files`
    writes a model folder with it, and `bellman-matsya project` the files of a
    project folder."""
    folder = Path(folder)
    paths = list(texts)
    _check_targets(folder, paths)
    for relative, text in texts.items():
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(path, WRITE_FLAGS, 0o666)
        except OSError:
            # a symbolic link put at the file's name after the check is
            # refused by the check, with its message; any other fault is raised
            _check_targets(folder, [relative])
            raise
        with open(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
    return [folder / relative for relative in paths]


class MatsyaClient:
    """A client of the Matsya service of spec 0.3 for one Matsya token.

    Parameters
    ----------
    token : str
        The Matsya token, ``msy_`` followed by 32 hexadecimal characters. An
        empty text sends no ``Authorization`` header, which the service
        refuses.
    server_url : str
        The service's address, without a route.
    anthropic_api_key : str, optional
        A personal Anthropic API key, written by its name, whose Anthropic
        account is charged for the language-model calls of the jobs, turns
        and replies the client starts. Left at `None`,
        the service's own key is used; the constructor reads neither the
        environment nor the key file that the command line reads. The key
        is kept without its surrounding whitespace; one that is then empty
        or holds a character other than the visible ASCII characters `!` to
        `~` raises `ValueError` with the sentence `The personal Anthropic
        key is empty or contains a space, a line break or a character
        outside printable ASCII`, before any request.

    Every method returns the service's JSON answer, except `job_files`,
    which returns the paths it wrote. `last_text` holds the text of the
    service's latest answer as it arrived, which the command prints with
    ``--json``. A held key is sent only with `submit_job`, `start_job`'s
    job request, `ask`'s turn request and `add_entry` of a `user` entry
    that names `replies_to`, and those calls are refused before their first
    request at an address that fails `key_destination_allowed`
    (`check_key_destination`), unless `key_over_http_accepted()` was true
    when the client was constructed, the operator's testing override
    (D-021-4); the answers of a job and a turn report the
    credential the service used as `credential_source`, `client` or
    `service`. No message of the client shows the Matsya token or the key,
    and its `repr` shows only the service address.
    """

    def __init__(
        self, token: str, server_url: str, *, anthropic_api_key: str | None = None
    ) -> None:
        self.token = token
        self.server_url = server_url.rstrip("/")
        self.last_text = ""
        self._anthropic_api_key = (
            None if anthropic_api_key is None else check_anthropic_key(anthropic_api_key)
        )
        # the testing override of D-021-4 is read once, here, for the opener
        # and for `check_key_destination` alike
        self._key_over_http = key_over_http_accepted()
        self._opener = _build_opener(self.server_url, self._hidden, key_over_http=self._key_over_http)
        self._warned_key_over_http = False

    def __repr__(self) -> str:
        return f"MatsyaClient(server_url={self.server_url!r})"

    @property
    def holds_personal_key(self) -> bool:
        """Whether the client holds a personal Anthropic key, which it sends
        with a job, a turn and a reply that may continue a job."""
        return self._anthropic_api_key is not None

    def check_key_destination(self) -> None:
        """Refuse, with `MatsyaError` and before any request, to send a held
        personal Anthropic key to an address other than an `https` address
        or an `http` address whose host is literally `localhost`,
        `127.0.0.1` or `::1` (`key_destination_allowed`).
        A client that holds no key is never refused. `submit_job`,
        `start_job`, `ask`, `add_entry` of a `user` entry that names
        `replies_to` and the project folder's `submit` call it before their
        first request, so that no session, entry, job or turn is created for
        work the client will not send with the key; the client never sends
        such a request without the key, so that the work never runs under
        the service's key in place of the holder's. Under the operator's
        testing override (D-021-4), read once when the client is constructed
        for this check and for the opener alike, the key is sent to such an
        address and `KEY_OVER_HTTP_WARNING` is printed on standard error once
        per client; a client built before the variable is set keeps
        refusing."""
        if self._anthropic_api_key is None or key_destination_allowed(self.server_url):
            return
        if not self._key_over_http:
            raise MatsyaError(self._hidden(_key_destination_refusal(self.server_url)))
        if not self._warned_key_over_http:
            print(self._hidden(KEY_OVER_HTTP_WARNING.format(address=self.server_url)), file=sys.stderr)
            self._warned_key_over_http = True

    # -- one request

    def _hidden(self, text: str) -> str:
        """The text with the Matsya token and the personal Anthropic key
        replaced by `TOKEN_MASK` and `KEY_MASK`, the longer secret first, so
        that no message shows either."""
        held = [(self.token, TOKEN_MASK), (self._anthropic_api_key, KEY_MASK)]
        for secret, mask in sorted(
            ((secret, mask) for secret, mask in held if secret), key=lambda pair: -len(pair[0])
        ):
            text = text.replace(secret, mask)
        return text

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        data: bytes | None = None,
        content_type: str | None = None,
        personal_key: bool = False,
    ) -> Any:
        """Send one request to the route `path` and return the service's
        JSON answer; a refusal raises `MatsyaError` or one of its subclasses,
        as does a redirect to another scheme, host or port
        (`_SameHostRedirects`). An exchange that `http.client` cannot
        complete, such as an answer whose status line it cannot read, raises
        `MatsyaError` naming only the class of the failure, since the
        failure's text may repeat a secret. `body`
        is sent as JSON; `data`, with its `content_type`, is sent as it
        stands, as a published archive is.
        With `personal_key` true, a held personal Anthropic key is sent in
        the header `ANTHROPIC_KEY_HEADER`, beside the Matsya token and never
        without it, once its destination has been checked again."""
        # imported here, since the package's __init__ imports this module first
        from bellman_matsya import __version__

        headers = {"Accept": "application/json", "User-Agent": f"bellman-matsya-client/{__version__}"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
            if personal_key and self._anthropic_api_key is not None:
                self.check_key_destination()
                headers[ANTHROPIC_KEY_HEADER] = self._anthropic_api_key
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif data is not None:
            headers["Content-Type"] = content_type or "application/octet-stream"
        request = urllib.request.Request(
            self.server_url + path, data=data, headers=headers, method=method
        )
        try:
            with self._opener.open(request, timeout=REQUEST_TIMEOUT) as answer:
                text = answer.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            raise self._refusal(error) from None
        except urllib.error.URLError as error:
            raise MatsyaError(
                self._hidden(
                    f"The Matsya service at {self.server_url} could not be reached: {error.reason}."
                )
            ) from None
        except OSError as error:
            raise MatsyaError(
                self._hidden(f"The Matsya service at {self.server_url} did not answer: {error}.")
            ) from None
        except http.client.HTTPException as error:
            # its text may repeat the service's status line, and with it a
            # secret, so only the name of its class is shown
            raise MatsyaError(
                self._hidden(
                    f"The Matsya service at {self.server_url} could not be used: the HTTP "
                    f"exchange failed ({type(error).__name__})."
                )
            ) from None
        self.last_text = text
        try:
            return json.loads(text)
        except ValueError:
            # the path may hold an identifier the service gave
            raise MatsyaError(self._hidden(f"The answer of {method} {path} is not JSON.")) from None

    def _refusal(self, error: urllib.error.HTTPError) -> MatsyaError:
        """The error for a refused request: its status and the service's own
        message, with the two secrets replaced; for a refused Matsya token
        (401), how to supply one; and for a reply refused because the job it
        would continue ran under a personal key and the reply carries none
        (`REPLY_NEEDS_KEY`), how to supply a key
        (`KEY_REMEDY`, §2.5)."""
        try:
            text = error.read().decode("utf-8", "replace")
        except (OSError, http.client.HTTPException):
            # a body that cannot be read, whose error may repeat a secret,
            # is treated as no body
            text = ""
        status = error.code
        detail = self._hidden(
            _service_message(text) or str(error.reason or "") or "the service gave no message"
        )
        if status >= 500:
            return ServerError(
                f"The service could not answer ({status}): {_sentence(detail)}", status, detail
            )
        message = f"The service refused the request ({status}): {_sentence(detail)}"
        if detail.strip().rstrip(".") == REPLY_NEEDS_KEY:
            message += " " + KEY_REMEDY
        if status == 401:
            return AuthenticationError(
                f"{message} Run bellman-matsya configure to save the Matsya token AAS gave you, "
                "or set BELLMAN_MATSYA_TOKEN.",
                status,
                detail,
            )
        if status == 413:
            return ContextTooLargeError(message, status, detail)
        if status == 429:
            held = error.headers.get("Retry-After") if error.headers else None
            retry_after = int(held) if held and held.isdigit() else None
            wait = f" Try again in {retry_after} seconds." if retry_after else ""
            return RateLimitError(message + wait, status, detail, retry_after)
        return MatsyaError(message, status, detail)

    def _wait(
        self,
        read: Callable[[], dict[str, Any]],
        final_states: tuple[str, ...],
        interval: float,
        on_change: Callable[[dict[str, Any]], None] | None,
        timeout: float | None,
        name: str,
    ) -> dict[str, Any]:
        """Call `read` every `interval` seconds until its answer's state is
        final and return that answer; `on_change` receives each answer whose
        state, step or cycle differs from the one before. Its messages,
        which hold an identifier and a state the service gave, pass through
        `_hidden`."""
        started = time.monotonic()
        seen = None
        while True:
            answer = read()
            if not isinstance(answer, dict) or "state" not in answer:
                raise MatsyaError(self._hidden(f"The service's answer on {name} holds no state."))
            progress = answer.get("progress") or {}
            observed = (answer["state"], progress.get("step"), progress.get("cycle"))
            if observed != seen:
                seen = observed
                if on_change is not None:
                    on_change(answer)
            if answer["state"] in final_states:
                return answer
            if timeout is not None and time.monotonic() - started >= timeout:
                raise MatsyaError(
                    self._hidden(
                        f"{name} had not ended after {timeout:g} seconds; its state is {answer['state']}."
                    )
                )
            time.sleep(interval)

    # -- the index

    def index(self) -> dict[str, Any]:
        """`GET /v1/index`: the digest of the retrieval index the service
        reads, the index's embedding model, and the ID and the version of
        the service's default configuration."""
        return self._request("GET", "/v1/index")

    # -- the configurations

    def publish_configuration(self, folder: str | Path) -> dict[str, Any]:
        """`POST /v1/configurations`: publish a checked configuration folder,
        sent as a ZIP archive whose entries are the folder's files by their
        relative paths (`configuration_archive`), and return the service's
        answer, `{"configuration_id": ..., "version": ...}`: the ID, the
        SHA-256 digest of the folder's `manifest.json`, under which the
        service installed the folder, 201 for a new ID and 200 for an ID
        already published. The service refuses the request for a principal
        without administrator permission (403), and a malformed or unchecked
        configuration (422) or one beyond 24 MiB (413), each raised as
        `MatsyaError` with the service's message. Publication changes the
        default not at all. A symbolic link within the folder is refused with
        `ValueError` before any request."""
        data = configuration_archive(folder)
        return self._request("POST", "/v1/configurations", data=data, content_type="application/zip")

    def set_default_configuration(self, configuration_id: str) -> dict[str, Any]:
        """`PUT /v1/configurations/default`: make a published configuration
        the default, which a request that names no ID takes, and return
        `{"previous_configuration_id": ..., "configuration_id": ...,
        "version": ...}`. The service refuses the request for a principal
        without administrator permission (403) and an ID it has not
        published (404). Jobs and turns already accepted keep the ID pinned
        to them. A malformed ID raises `ValueError` before any request."""
        _check_configuration_id(configuration_id)
        return self._request(
            "PUT", "/v1/configurations/default", {"configuration_id": configuration_id}
        )

    def search(
        self,
        query: str,
        limit: int | None = None,
        collections: list[str] | None = None,
        source_ids: list[str] | None = None,
        boosts: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """`POST /v1/search`: the passages of the index that best match
        `query`, with the index's digest.

        `limit` is the number of passages, from 1 to 20 (the service's
        default is 8); `collections` names the collections searched among
        `repository`, `literature`, `articles`, `hark` and `buffer_stock`
        (by default, every collection your Matsya token may read);
        `source_ids` restricts the search to the sources named; `boosts`
        multiplies the weight of a collection searched. An argument left at
        `None` is not sent.
        """
        body: dict[str, Any] = {"query": query}
        if limit is not None:
            body["limit"] = limit
        if collections is not None:
            body["collections"] = list(collections)
        if source_ids is not None:
            body["source_ids"] = list(source_ids)
        if boosts is not None:
            body["boosts"] = dict(boosts)
        return self._request("POST", "/v1/search", body)

    def passage(self, passage_id: str, index_digest: str | None = None) -> dict[str, Any]:
        """`GET /v1/passages/{passage_id}`: one passage of the index, or of
        the earlier version of the index that `index_digest` names."""
        path = f"/v1/passages/{_segment(passage_id)}"
        if index_digest is not None:
            path += "?" + urllib.parse.urlencode({"index_digest": index_digest})
        return self._request("GET", path)

    # -- jobs of architect mode

    def submit_job(
        self,
        source_text: str | None = None,
        max_cycles: int | None = None,
        session: str | None = None,
        force: bool | None = None,
        *,
        target: str,
        paper: bool = False,
        starting_declaration: dict[str, str] | None = None,
        configuration_id: str | None = None,
        model_key: str | None = None,
        source_cluster: str | None = None,
        formulation: str | None = None,
        reviewed_through: int | None = None,
        delivery_id: str | None = None,
    ) -> dict[str, Any]:
        """`POST /v1/model-iterations`: start a job of architect mode, and
        return its identifier, its state `queued`, the configuration ID the
        service resolved for it and its status route.

        The job reads one of two source materials: `source_text`, sent as a
        model description, ``{"kind": "description", "text": ...}``, or,
        with `paper` true, as a paper's text in Markdown or LaTeX,
        ``{"kind": "paper", "text": ...}``; or `session`, the identifier of
        a session whose entries the service reads when the job starts, with
        no source sent, a session that holds a `paper` entry being read as a
        paper. `paper` marks `source_text` alone, and with `session` it
        raises `ValueError` before any request. `target`,
        required and written by its name, is the level of the declaration
        the job returns, one of `TARGETS`: `stage`, `period`, `trellis` or
        `recipe`; another word raises `ValueError`
        before any request. `max_cycles` limits the cycles of writing and
        checking. `force` sends the job on to writing when preparation ends
        with questions; every assumption Prose-to-Bellman-Sym then supplies
        is recorded. `starting_declaration` maps the names of a
        declaration's files, such as `example.bl`, `period.yml` or the
        methods addition `stages/example/methods.bl`, to their texts: the
        files the job's first cycle starts from, which the service
        elaborates at the target
        and, when the elaborator refuses them, gives Prose-to-Bellman-Sym to
        repair; `bellman-matsya project submit` sends the files of a project
        folder's `declaration/` in it. `configuration_id`
        names a published configuration the job runs under; left at `None`,
        the service resolves its default and the answer names it.
        `model_key` and `source_cluster`, a pair of
        lowercase identifiers given together or not at all, exclude the
        job's own source cluster from what it reads (§4). An optional
        `formulation` names one model when the source states several; the
        service accepts a nonempty description of at most 500 characters.
        An optional argument left at `None` is not sent. A held personal
        Anthropic key is sent with the request, and at an address that
        fails `key_destination_allowed` the job is refused with
        `MatsyaError` before the request; the
        answer's `credential_source` is `client` when the service runs the
        job with that key. With `session`, `reviewed_through` names the last
        entry of the session the user reviewed: the service fixes the job's
        source material when it accepts the job, its answer names
        `reviewed_through`, `revision` and `entry_numbers`, and a session
        that holds an entry after it is refused with 409 and the sentence
        naming each such entry (specification 0.6, unit G1); a service
        built before that refuses the field with 422, and `submit_prepared`
        checks the capability first. `delivery_id`, a string of 1 to 64
        characters, names the request: a repeated request under it returns
        the job held, its present state and `repeated` true, and creates
        nothing (specification 0.6, unit G1).
        """
        self.check_key_destination()
        _check_reviewed_through(reviewed_through, session)
        if delivery_id is not None and not (
            isinstance(delivery_id, str) and 0 < len(delivery_id) <= 64
        ):
            raise ValueError("delivery_id is a string of 1 to 64 characters.")
        given = [value for value in (source_text, session) if value is not None]
        if len(given) != 1:
            raise ValueError("A job takes exactly one of source_text and session.")
        _check_configuration_id(configuration_id)
        _check_cluster(model_key, source_cluster)
        _check_formulation(formulation)
        if paper and source_text is None:
            raise ValueError(
                "paper marks source_text as a paper's text; a job from a session reads the "
                "session's entries, a paper entry among them."
            )
        _check_target(target)
        body: dict[str, Any] = {}
        if source_text is not None:
            body["source"] = {"kind": "paper" if paper else "description", "text": source_text}
        else:
            body["session"] = session
        if reviewed_through is not None:
            body["reviewed_through"] = reviewed_through
        body["target"] = target
        if max_cycles is not None:
            body["max_cycles"] = max_cycles
        if force is not None:
            body["force"] = force
        if starting_declaration is not None:
            body["starting_declaration"] = dict(starting_declaration)
        if configuration_id is not None:
            body["configuration_id"] = configuration_id
        if model_key is not None:
            body["model_key"] = model_key
            body["source_cluster"] = source_cluster
        if formulation is not None:
            body["formulation"] = formulation
        if delivery_id is not None:
            body["delivery_id"] = delivery_id
        return self._request("POST", "/v1/model-iterations", body, personal_key=True)

    def submit_prepared(
        self, prepared: dict[str, Any], delivery_id: str | None = None
    ) -> dict[str, Any]:
        """Submit the job of a prepared-inputs file as `read_prepared_inputs`
        returns it, sending its texts as they stand and reading no file
        (specification 0.6, unit G1).

        The service's index answer is read first (`GET /v1/index`): a
        service that does not name the capability `CAPTURE` among its
        `capabilities`, as one built before unit G1 does not, is refused
        with `MatsyaError` and a sentence naming the service, before any job
        request, so that the client never claims a capture the service does
        not make. Otherwise the job is submitted from the file's session
        with its `reviewed_through` (`submit_job`), and a session that has
        changed since the review is refused by the service with 409. With
        `delivery_id`, the request is named, so that sending it again after
        a lost answer returns the job held and creates no second one; a
        service that does not name `JOB_DELIVERY` is then refused in the
        same way before the job request.

        Returns `{"session", "reviewed_through", "target", "files",
        "capabilities", "job"}`: the file's session, reviewed entry and
        target; each file of the starting declaration as `{"name", "path",
        "sha256"}`, in the order of the names, `path` from the file's
        `paths` or `None`, and `sha256` the digest of the text sent; the
        capabilities the service named; and the service's answer to the job
        request."""
        self.check_key_destination()
        session, reviewed = prepared["session"], prepared["reviewed_through"]
        index = self.index()
        capabilities = index.get("capabilities") if isinstance(index, dict) else None
        named = list(capabilities) if isinstance(capabilities, list) else []
        if CAPTURE not in named:
            raise MatsyaError(
                self._hidden(
                    f"The service at {self.server_url} does not name the capability {CAPTURE} in "
                    "its index answer, so it would build the job from the session's text as it "
                    "stands when the job starts, not from the history reviewed through entry "
                    f"{reviewed}; the prepared inputs were not submitted. bellman-matsya job "
                    f"submit --session {session} --target {prepared['target']} submits a job "
                    "that reads the session as it stands."
                )
            )
        if delivery_id is not None and JOB_DELIVERY not in named:
            raise MatsyaError(
                self._hidden(
                    f"The service at {self.server_url} does not name the capability "
                    f"{JOB_DELIVERY} in its index answer, so it would refuse a job request that "
                    "names a delivery identifier; the prepared inputs were not submitted."
                )
            )
        files = prepared.get("starting_declaration")
        job = self.submit_job(
            session=session,
            reviewed_through=reviewed,
            target=prepared["target"],
            starting_declaration=files,
            max_cycles=prepared.get("max_cycles"),
            force=prepared.get("force"),
            configuration_id=prepared.get("configuration_id"),
            model_key=prepared.get("model_key"),
            source_cluster=prepared.get("source_cluster"),
            formulation=prepared.get("formulation"),
            delivery_id=delivery_id,
        )
        paths = prepared.get("paths") or {}
        return {
            "session": session,
            "reviewed_through": reviewed,
            "target": prepared["target"],
            "files": [
                {
                    "name": name,
                    "path": paths.get(name),
                    "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                }
                for name, text in sorted((files or {}).items())
            ],
            "capabilities": named,
            "job": job,
        }

    def job(self, job_id: str, view: str = "products") -> dict[str, Any]:
        """`GET /v1/model-iterations/{job_id}?view=...`: a job's state; its
        label (`label`), whose `text` gives the session's
        name, the job's target, the version of the
        session's text the job read, the job's number and its state, such as
        "Household with firms · trellis · version 2 · job 7 · running", and
        for a job of no session its target and its state, such as "trellis ·
        queued"; whether its cancellation was requested
        (`cancel_requested`); its progress (its step and cycle); its events;
        the configuration ID the service pinned to it, `configuration_id`,
        and the digests of its accepted request, its fixed source and its
        selected index, `request_sha256`, `source_sha256` and
        `index_digest`, each `null` until fixed; the
        credential the service selected for the job's language-model calls,
        `credential_source`, `client` for the holder's personal Anthropic
        key and `service` for the service's own, absent
        from a service built before personal keys were accepted; and, once
        it has ended,
        its record under `result` or its error code under `error`, such as
        `provider_rejected_credential` for a key the provider refused.

        `view` selects what the answer holds of an ended job's record:
        `products`, the default, its final products and
        the material of its report, the last cycle's judging and comparison
        under `last_cycle`, the latest available files under
        `available_writing`, and `cycles_run`, the number of cycles run; or
        `full`, the record as the job store keeps it, every cycle and
        every call among them, which training reads. A job that holds no
        record is answered alike in both views.
        """
        query = urllib.parse.urlencode({"view": view})
        return self._request("GET", f"/v1/model-iterations/{_segment(job_id)}?{query}")

    def wait_job(
        self,
        job_id: str,
        interval: float = 5,
        on_change: Callable[[dict[str, Any]], None] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Ask for a job's state every `interval` seconds until the job has
        ended, `converged`, `not_converged`, `needs_input`, `cancelled`,
        `failed` or `interrupted`, and return the service's last answer, in
        the products view. `on_change` is called with each answer whose
        state, step or cycle differs from the one before; after `timeout`
        seconds the wait ends with `MatsyaError`."""
        return self._wait(
            lambda: self.job(job_id), JOB_FINAL_STATES, interval, on_change, timeout, f"Job {job_id}"
        )

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        """`POST /v1/model-iterations/{job_id}/cancel`, with no body: cancel
        a job of the user's own, and return the job as
        `job` returns it.

        A queued job is `cancelled` at once and never runs. A running job is
        returned `running`, with `cancel_requested` true, and stops before
        its next call to the language-model provider: a call already sent
        finishes and is charged, and the job then ends `cancelled` with its
        record, which keeps the usage of the calls it made. A job that has
        ended cannot be cancelled: the service answers 409 with the message
        "The job has ended", raised as `MatsyaError` with `status` 409, as
        every refusal is raised.
        """
        return self._request("POST", f"/v1/model-iterations/{_segment(job_id)}/cancel")

    def job_files(
        self,
        job_id: str,
        folder: str | Path,
        overwrite: bool = False,
        all_iterates: bool = False,
    ) -> list[Path]:
        """Write an ended job's model folder into `folder`,
        new or empty, and return the paths written.

        From the products view of the job: `economics.md`, the model prose
        after a front matter naming the job, its label, whose text names the
        job's target, its session, the version of the session's text and
        the date the job ended; `report.md`, the report of `report_text`;
        under `declaration/`, the files of the job's target:
        each stage file `<key>.bl` of the latest available writing as
        `stages/<key>/<key>.bl`, the writer's note, when it leaves something
        open, as `stages/<key>/<key>.md` beside a single stage and as
        `notes.md` otherwise, and each period, trellis, recipe
        (`spec.yml`), calibration or settings file and each methods
        addition the products hold, placed by its name; and
        `record.json`, the job as the service returned it in the products
        view. With `all_iterates` true, the current record also writes
        `iterates/initial/` for the first declaration and
        `iterates/cycle-<n>/` for each following declaration, each with the
        prose from which it was written; the full record is
        `iterates/record-full.json`. Older records retain their original
        round-trip layout.

        A folder that holds anything is refused with `FileExistsError`
        before any request, unless `overwrite` is true, which replaces the
        files of the same names and leaves the others. A job that holds no
        record, a record that names a file the client does not write (a
        methods file in YAML, a name with a folder part other than
        `calibration/<file>`, `settings/<file>`, `stages/<key>/methods.bl`
        or `stages/<key>/methods.<variant>.bl`, or a name beginning with a
        dot), or two files at one path raise `MatsyaError` before
        anything is written. A path within the folder that is, or passes
        through, a symbolic link is refused with `FileExistsError` before
        anything is written, since the link's target may lie outside the
        folder. Each file is opened without following a symbolic link at
        its own name (`O_NOFOLLOW`, which Windows lacks), so that a link
        put there after that check is refused in the same way; the files
        before it are then already written.
        """
        folder = Path(folder)
        check_folder(folder, overwrite)
        job = self.job(job_id)
        received = self.last_text
        if not isinstance(job.get("result"), dict):
            state = job.get("state")
            if job.get("error"):
                state = f"{state}, error {job['error']}"
            raise MatsyaError(self._hidden(f"Job {job_id} holds no record; its state is {state}."))
        texts = _folder_texts(job)
        if all_iterates:
            texts.update(_iterate_texts(self.job(job_id, view="full")))
            # `--json` prints the products view, the answer `record.json` holds
            self.last_text = received
        _check_paths(list(texts), str(job_id))
        return write_texts(folder, texts)

    def export_job(
        self, job_id: str, folder: str | Path, *, overwrite: bool = False
    ) -> dict[str, Any]:
        """Save a job's full answer, `GET /v1/model-iterations/{job_id}?view=full`,
        as `job.json` in `folder`, for any state of the job, a job that has
        ended with no record among them, and return that answer.
        The file holds the job's identifier, its state,
        its error, its pinned configuration ID, its digests and, when the
        job holds one, its full record. The folder is created when it does
        not exist; an existing `job.json` is refused with `FileExistsError`
        before any request unless `overwrite` is true. The file is written
        whole under a temporary name, then made visible as `job.json` in
        one operation, so that no reader sees a part of it. `last_text`
        holds the answer as it arrived, which `bellman-matsya job export
        --json` prints."""
        folder = Path(folder)
        target = folder / EXPORT_FILE
        if folder.exists() and not folder.is_dir():
            raise FileExistsError(f"{folder} is a file; name a folder.")
        if target.is_symlink() or (target.exists() and not overwrite):
            raise FileExistsError(
                f"{target} exists; export into another folder, or replace it with --overwrite "
                "(overwrite=True in Python)."
            )
        job = self.job(job_id, view="full")
        folder.mkdir(parents=True, exist_ok=True)
        text = json.dumps(job, indent=2, ensure_ascii=False) + "\n"
        temporary = folder / f".{EXPORT_FILE}.{os.getpid()}.part"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        try:
            with open(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if target.is_symlink():
                raise FileExistsError(f"{target} is a symbolic link; nothing is written through it.")
            if overwrite:
                os.replace(temporary, target)
            else:
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    raise FileExistsError(
                        f"{target} exists; export into another folder, or replace it with "
                        "--overwrite (overwrite=True in Python)."
                    ) from None
        finally:
            if temporary.exists():
                temporary.unlink()
        return job

    def start_job(
        self,
        path: str | Path,
        name: str | None = None,
        session: str | None = None,
        no_session: bool = False,
        max_cycles: int | None = None,
        force: bool | None = None,
        *,
        target: str,
        paper: bool = False,
        configuration_id: str | None = None,
        model_key: str | None = None,
        source_cluster: str | None = None,
        formulation: str | None = None,
    ) -> dict[str, Any]:
        """Start a job of architect mode from a file, kept in a session, as
        `bellman-matsya job submit <file> --target <target>` does, and return the
        service's answers.

        The file is text in UTF-8, Markdown, LaTeX or plain text: a model
        description or, with `paper` true, a paper, as `bellman-matsya job submit
        <file> --paper` marks it. It is appended as one entry, of the kind
        `user` or, for a paper, `paper`, to a new session named after the
        file, its name without the extension, or `name`; with `session`, to
        that existing session. The job is then started from the session,
        with no source sent, so that its questions are appended to the
        session, where the user replies to them and asks questions in
        conversation mode. With `no_session` true, the text is sent as the
        job's source, a description or a paper, and no session is created,
        so the job's questions stand in its record only. A PDF, known by its
        name or its first bytes (`is_pdf`), is refused with `ValueError` and
        the sentence `PDF_REFUSAL`, whatever the other arguments.
        `target`, required and written by its name, is the
        level of the declaration the job returns, `stage`, `period`,
        `trellis` or `recipe`; `target`,
        `max_cycles`, `force`, `configuration_id`, `model_key`,
        `source_cluster` and `formulation` are sent as `submit_job` sends them.

        The answer is ``{"session": ..., "entry": ..., "job": ...}``: the
        new session's record, or `None` where none was created; the answer
        to the appended entry, the session's listing with `entry`, or
        `None`; and the job's answer, its identifier, its state `queued` and
        its status route. An argument the client refuses raises
        `ValueError`, a target outside the four words and a PDF among them,
        and a file it cannot read `OSError`, before any request, so that no
        session is created for a job the client refuses. A held personal
        Anthropic key is sent with the job's request alone, and at an
        address that fails `key_destination_allowed` the call raises
        `MatsyaError` before its first request, so that it creates no
        session and appends no entry. When the service
        refuses the entry or the job after the session was created, the
        refusal's message names the session and the command that starts
        the job from it.
        """
        self.check_key_destination()
        _check_target(target)
        _check_configuration_id(configuration_id)
        _check_cluster(model_key, source_cluster)
        _check_formulation(formulation)
        if session is not None and no_session:
            raise ValueError("A job takes session or no_session, not both.")
        if name is not None and (session is not None or no_session):
            raise ValueError(
                "name names the session start_job creates, and is not taken with session "
                "or no_session."
            )
        path = Path(path)
        data = path.read_bytes()
        options = {
            "target": target,
            "max_cycles": max_cycles,
            "force": force,
            "configuration_id": configuration_id,
            "model_key": model_key,
            "source_cluster": source_cluster,
            "formulation": formulation,
        }
        if is_pdf(path.name, data):
            raise ValueError(PDF_REFUSAL)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{path} is not text in UTF-8.") from None
        if not text.strip():
            raise ValueError(f"{path} holds no text.")
        if no_session:
            # a paper's text is sent unchanged, so that the lines the record's
            # references name are the lines of the file
            job = self.submit_job(source_text=text, paper=paper, **options)
            return {"session": None, "entry": None, "job": job}
        created = None
        if session is None:
            created = self.new_session(path.stem if name is None else name)
            session = created["id"]
        entry = None
        try:
            entry = self.add_entry(session, text, kind="paper" if paper else "user")
            job = self.submit_job(session=session, **options)
        except MatsyaError as error:
            # what the session received stays in it, and the message names it
            if entry is not None:
                retry = f"bellman-matsya job submit --session {session} --target {target}"
                if max_cycles is not None:
                    retry += f" --max-cycles {max_cycles}"
                if force:
                    retry += " --force"
                if configuration_id is not None:
                    retry += f" --configuration-id {configuration_id}"
                if model_key is not None:
                    retry += f" --model-key {model_key} --source-cluster {source_cluster}"
                if formulation is not None:
                    retry += f" --formulation {shlex.quote(formulation)}"
                held = (
                    f"Session {session} holds the text of {path} as entry "
                    f"{entry['entry']['number']}, and no job was started from it; start one "
                    f"with: {retry}"
                )
            elif created is not None:
                held = f"Session {session} was created and holds no entry."
            else:
                raise
            # the session's identifier is the service's
            error.args = (self._hidden(f"{error} {held}"),)
            raise
        return {"session": created, "entry": entry, "job": job}

    # -- sessions

    def new_session(self, name: str) -> dict[str, Any]:
        """`POST /v1/sessions`: a new session of this name, with no entries."""
        return self._request("POST", "/v1/sessions", {"name": name})

    def add_entry(
        self,
        session_id: str,
        text: str | None,
        kind: str = "user",
        replies_to: int | None = None,
        delivery_id: str | None = None,
    ) -> dict[str, Any]:
        """`POST /v1/sessions/{session_id}/entries`: append one entry, and
        return the session's listing with the entry appended (`entry`),
        whether the delivery was repeated (`repeated`) and the preparation
        attempt the entry started (`scheduled`, or `None`).

        `kind` is `user`, text the user writes; `paper`, the text of a paper;
        or `acceptance`, which holds no text (`text` is `None`) and names in
        `replies_to` the number of the `answer` entry it accepts. A `user`
        entry whose `replies_to` names a question of a job awaiting an answer
        starts that job's next preparation attempt. A request with a
        `delivery_id` the session already holds appends nothing and returns
        the entry held.

        A `user` entry that names `replies_to` carries a held personal
        Anthropic key, since the service may treat it as a reply that
        schedules a new attempt, and at an address that fails
        `key_destination_allowed` it is refused with `MatsyaError` before
        the request; `scheduled` then reports
        the attempt's `credential_source`. A reply to a question of a job
        that ran under a personal key, sent without one, is refused by the
        service (422), and the message says how to supply a key.
        """
        personal_key = kind == "user" and replies_to is not None
        if personal_key:
            self.check_key_destination()
        body: dict[str, Any] = {"kind": kind}
        if text is not None:
            body["text"] = text
        if replies_to is not None:
            body["replies_to"] = replies_to
        if delivery_id is not None:
            body["delivery_id"] = delivery_id
        return self._request(
            "POST", f"/v1/sessions/{_segment(session_id)}/entries", body, personal_key=personal_key
        )

    def session(self, session_id: str) -> dict[str, Any]:
        """`GET /v1/sessions/{session_id}`: the session's numbered entries,
        its revision, the job awaiting an answer, its selected job
        (`selected_job`, or `None`), its jobs in the order they were
        created, each as `{"id", "state", "revision", "current", "label"}`,
        and its turns."""
        return self._request("GET", f"/v1/sessions/{_segment(session_id)}")

    def select_job(self, session_id: str, job_id: str | None) -> dict[str, Any]:
        """`POST /v1/sessions/{session_id}/selected-job`: make the job
        `job_id`, a job of the session that holds a record, the session's
        selected job, whose outputs a question asked in the session reads;
        `None` clears the selection, and a question then
        reads the session's latest current job that holds a record. Returns
        the session's listing, as `session` does. The end of a job never
        changes the selection."""
        return self._request(
            "POST", f"/v1/sessions/{_segment(session_id)}/selected-job", {"job": job_id}
        )

    # -- turns of conversation mode

    def turn(self, session_id: str, turn_id: str) -> dict[str, Any]:
        """`GET /v1/sessions/{session_id}/turns/{turn_id}`: a turn's state,
        `queued`, `running`, `finished`, `failed` or `interrupted`, its
        progress, its `credential_source` and, once it is
        finished, its record."""
        return self._request(
            "GET", f"/v1/sessions/{_segment(session_id)}/turns/{_segment(turn_id)}"
        )

    def wait_turn(
        self,
        session_id: str,
        turn_id: str,
        interval: float = 2,
        on_change: Callable[[dict[str, Any]], None] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Ask for a turn's state every `interval` seconds until it is
        `finished`, `failed` or `interrupted`, and return the service's last
        answer; `on_change` and `timeout` act as in `wait_job`."""
        return self._wait(
            lambda: self.turn(session_id, turn_id),
            TURN_FINAL_STATES,
            interval,
            on_change,
            timeout,
            f"Turn {turn_id}",
        )

    def ask(
        self,
        session_id: str,
        question: str,
        stage_file_path: str | Path | None = None,
        index_digest: str | None = None,
        delivery_id: str | None = None,
        interval: float = 2,
        on_change: Callable[[dict[str, Any]], None] | None = None,
        timeout: float | None = None,
        configuration_id: str | None = None,
    ) -> dict[str, Any]:
        """Ask one question in a session and return the turn once it has
        ended.

        `POST /v1/sessions/{session_id}/turns` appends the question as an
        entry and starts the turn; the turn is then read every `interval`
        seconds until it has ended (`wait_turn`). A finished turn holds its
        record, whose `result` holds the status (`answered`, `needs_input`
        or `incomplete`), the answer, the citations, Matsya's questions,
        `job`, the identifier and label of the job whose outputs the turn
        read without a request, `{"id", "label"}`, or `None`, and
        `job_started`, the identifier and label of the job the turn started
        from the session at the user's request in the question, or `None`;
        `wait_job` and `job_files` follow that job.
        `stage_file_path` names a stage file whose text is sent with the
        question; the service elaborates it, and the conversation role reads
        its dossier and never its text. `index_digest` names an earlier
        version of the index to read; a repeated request with the same
        `delivery_id` returns the turn already asked. `configuration_id`
        names a published configuration whose conversation role answers;
        left at `None`, the service resolves its default, and the turn's
        answers carry the ID pinned to it. A held personal
        Anthropic key is sent with the turn's request, not with the requests
        that read the turn, and at an address that fails
        `key_destination_allowed` the question is refused with `MatsyaError`
        before any request; the turn's
        `credential_source` is `client` when the service runs the turn, and
        a job the turn starts, with that key.
        """
        asked = self.start_turn(
            session_id,
            question,
            stage_file_path=stage_file_path,
            index_digest=index_digest,
            delivery_id=delivery_id,
            configuration_id=configuration_id,
        )
        return self.wait_turn(
            session_id, asked["id"], interval=interval, on_change=on_change, timeout=timeout
        )

    def start_turn(
        self,
        session_id: str,
        question: str,
        stage_file_path: str | Path | None = None,
        index_digest: str | None = None,
        delivery_id: str | None = None,
        configuration_id: str | None = None,
    ) -> dict[str, Any]:
        """`POST /v1/sessions/{session_id}/turns`: ask one question in a
        session and return the service's answer at once, without waiting for
        the turn (specification 0.6, unit G1): the turn's identifier, its
        state, the number of its question's entry, whether the delivery was
        repeated (`repeated`), the configuration ID pinned to it, its
        `credential_source` and its status route. `turn` and `wait_turn`
        read the turn later by its identifier, from this process or another.
        A `delivery_id` the session already holds returns the turn asked
        under it and starts nothing. The arguments, the personal key and the
        refusals before the request are those of `ask`."""
        self.check_key_destination()
        _check_configuration_id(configuration_id)
        body: dict[str, Any] = {"question": question}
        if stage_file_path is not None:
            body["stage_file"] = Path(stage_file_path).read_text(encoding="utf-8")
        if index_digest is not None:
            body["index_digest"] = index_digest
        if delivery_id is not None:
            body["delivery_id"] = delivery_id
        if configuration_id is not None:
            body["configuration_id"] = configuration_id
        return self._request(
            "POST", f"/v1/sessions/{_segment(session_id)}/turns", body, personal_key=True
        )
