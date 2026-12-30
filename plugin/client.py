#!/usr/bin/env python3
"""Pure stdlib REST client for the PDF Craft Transform API (https://api.pdfcraft.ai/v1/pcc-api)."""

from email.utils import parsedate_to_datetime
import http.client
import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_BASE = "https://api.pdfcraft.ai/v1/pcc-api"
SITE_URL = "https://pdfcraft.ai/"
API_KEYS_URL = "https://pdfcraft.ai/workspace/api-keys"
RECHARGE_URL = "https://pdfcraft.ai/recharge/"

USER_AGENT = "PDFCraft-Calibre-Plugin/1.0.2"
REQUEST_TIMEOUT = 30
UPLOAD_TIMEOUT = 180
DOWNLOAD_TIMEOUT = 180
DOWNLOAD_MAX_ATTEMPTS = 3
POLL_INITIAL = 2.0
POLL_MAX = 15.0
MAX_JSON_BYTES = 10 * 1024 * 1024
RETRYABLE_STATUS = {429, 502, 503, 504}


def task_web_url(task_id):
    return f"https://pdfcraft.ai/task/{quote(task_id, safe='')}"

TARGET_LANGUAGES = [
    ("en", "English"),
    ("zh-CN", "Chinese (Simplified)"),
    ("ja", "Japanese"),
    ("ko", "Korean"),
    ("de", "German"),
    ("fr", "French"),
    ("es", "Spanish"),
    ("it", "Italian"),
    ("pt", "Portuguese"),
    ("ru", "Russian"),
    ("ar", "Arabic"),
    ("hi", "Hindi"),
    ("nl", "Dutch"),
    ("pl", "Polish"),
    ("tr", "Turkish"),
    ("vi", "Vietnamese"),
    ("th", "Thai"),
    ("id", "Indonesian"),
    ("sv", "Swedish"),
    ("da", "Danish"),
    ("no", "Norwegian"),
    ("fi", "Finnish"),
]

VALID_TARGET_LANGUAGE_CODES = {code for code, _ in TARGET_LANGUAGES}

RENDERING_MODES = [
    ("bilingual", "Bilingual (Original + Translation)"),
    ("replace", "Translation Only (Replace Original)"),
    ("bilingual-inline", "Bilingual Inline"),
]


class NoRedirect(HTTPRedirectHandler):
    """Never forward Bearer credentials or mutate POST/PUT through HTTP redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class CancelledError(Exception):
    """Raised when the user cancels a running conversion in the UI."""


class PDFCraftApiError(Exception):
    """Structured error raised for non-2xx PDF Craft API or storage responses."""

    def __init__(self, status, message, code=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after

    def user_message(self):
        code_upper = (self.code or "").upper()
        if self.status == 401:
            return (
                "Authentication failed (HTTP 401). Please check your PDF Craft API key in "
                f"Preferences -> Plugins -> PDF Craft, or generate one at {API_KEYS_URL}."
            )
        if code_upper in ("DOWNLOAD_ACCESS_RESTRICTED", "DOWNLOAD_FAILED"):
            return str(self)
        if code_upper == "BALANCE_UNAVAILABLE":
            return (
                "PDF Craft could not verify your credit balance right now (HTTP 503). "
                "Please wait a moment and try again."
            )
        if self.status == 402 or code_upper == "BALANCE_EXHAUSTED":
            return (
                "Insufficient PDF Craft credits to run this conversion. "
                f"Please top up credits at {RECHARGE_URL} (pay-as-you-go available without a subscription)."
            )
        if code_upper == "ENCRYPTED_SOURCE_FILE":
            return (
                "This file is encrypted or password-protected and cannot be processed by PDF Craft. "
                "Please remove the password/encryption and try again."
            )
        if code_upper == "INVALID_SOURCE_FILE":
            return (
                "PDF Craft could not read this source file (it may be damaged or in an unsupported variant). "
                "Try re-exporting or repairing the file and running the conversion again."
            )
        if code_upper == "TRANSFORM_CONCURRENCY_LIMIT":
            return (
                "You already have 3 conversions running concurrently on PDF Craft. "
                "Please wait for one to finish and try again."
            )
        if self.code:
            return f"PDF Craft API error (HTTP {self.status}, {self.code}): {self}"
        return f"PDF Craft API error (HTTP {self.status}): {self}"


def validate_https_url(value):
    parsed = urlparse(value) if isinstance(value, str) else None
    if (
        not parsed
        or parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Invalid HTTPS storage URL returned by PDF Craft API")
    return value


def build_launch_payload(
    input_format,
    output_format,
    target_language=None,
    rendering_mode="bilingual",
    refinement="disabled",
    translation_prompt=None,
):
    """Build and strictly validate a LaunchRequest payload matching PDF Craft OpenAPI 1.0.0."""
    inp = (input_format or "").strip().lower()
    out = (output_format or "").strip().lower()
    lang = (target_language or "").strip() or None

    if inp not in ("pdf", "epub"):
        raise ValueError(f"Unsupported input_format: {input_format!r} (expected 'pdf' or 'epub')")
    if out not in ("epub", "pdf", "markdown"):
        raise ValueError(f"Unsupported output_format: {output_format!r}")

    if inp == "epub":
        if out != "epub":
            raise ValueError("EPUB input only supports EPUB output.")
        if not lang:
            raise ValueError("A target language is required when translating an EPUB file.")

    if out == "pdf" and not lang:
        raise ValueError("A target language is required when outputting a translated PDF.")

    if lang is not None and lang not in VALID_TARGET_LANGUAGE_CODES:
        raise ValueError(f"Unsupported target_language: {lang!r}")

    payload = {"output_format": out}

    if inp == "pdf":
        if refinement not in ("disabled", "refinement_with_footnotes"):
            raise ValueError(f"Unsupported refinement mode: {refinement!r}")
        payload["refinement"] = refinement

    if lang:
        payload["target_language"] = lang
        if out == "pdf":
            payload["rendering_mode"] = "replace"
        else:
            mode = rendering_mode if rendering_mode in ("replace", "bilingual", "bilingual-inline") else "bilingual"
            payload["rendering_mode"] = mode

        prompt_clean = (translation_prompt or "").strip()
        if prompt_clean:
            payload["translation_prompt"] = prompt_clean

    return payload


def _parse_retry_after(raw_value, fallback):
    if not raw_value:
        return fallback
    try:
        return max(fallback, float(raw_value))
    except ValueError:
        try:
            delta = parsedate_to_datetime(raw_value).timestamp() - time.time()
            return max(fallback, delta)
        except (TypeError, ValueError):
            return fallback


class PDFCraftClient:
    """Client for PDF Craft Transform API (create -> upload -> launch -> observe -> download)."""

    def __init__(self, api_key, api_base=API_BASE, opener=None, sleep_fn=time.sleep):
        self.api_key = (api_key or "").strip()
        self.api_base = api_base.rstrip("/")
        self._opener = opener or build_opener(NoRedirect())
        self._sleep = sleep_fn

    def _request(self, url, *, auth=False, payload=None, method=None, headers=None, timeout=REQUEST_TIMEOUT):
        req_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json" if auth else "*/*",
        }
        if headers:
            req_headers.update(headers)
        if auth:
            if not self.api_key:
                raise PDFCraftApiError(401, "Missing PDF Craft API key", code="UNAUTHENTICATED")
            req_headers["Authorization"] = f"Bearer {self.api_key}"

        data = None
        if isinstance(payload, (bytes, bytearray)):
            data = bytes(payload)
        elif payload is not None:
            req_headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")

        req = Request(url, data=data, headers=req_headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                if auth:
                    body = resp.read(MAX_JSON_BYTES + 1)
                    if len(body) > MAX_JSON_BYTES:
                        raise ValueError("API JSON response exceeded size limit")
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if "application/json" not in ctype:
                        raise ValueError(f"Expected JSON API response, got {ctype or 'unknown'}")
                    parsed = json.loads(body.decode("utf-8"))
                    if not isinstance(parsed, dict):
                        raise ValueError("API response must be a JSON object")
                    return parsed
                return resp.read()
        except HTTPError as err:
            retry_after = err.headers.get("Retry-After") if err.headers else None
            code = None
            msg = f"HTTP {err.code}"
            try:
                raw = err.read(MAX_JSON_BYTES)
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict):
                    detail = parsed.get("error")
                    if isinstance(detail, dict):
                        if isinstance(detail.get("code"), str):
                            code = detail["code"]
                        if isinstance(detail.get("message"), str):
                            msg = detail["message"]
                    elif isinstance(parsed.get("message"), str):
                        msg = parsed["message"]
            except (ValueError, OSError):
                pass
            finally:
                try:
                    err.close()
                except Exception:
                    pass
            raise PDFCraftApiError(err.code, msg, code=code, retry_after=retry_after) from None

    def create_transform(self, input_format, input_filename=None):
        body = {"input_format": input_format}
        if input_filename:
            clean_name = input_filename.strip()[:255]
            if clean_name:
                body["input_filename"] = clean_name
        return self._request(f"{self.api_base}/transforms", auth=True, payload=body, method="POST")

    def get_upload_urls(self, task_id):
        safe_id = quote(task_id, safe="")
        return self._request(f"{self.api_base}/transforms/{safe_id}/upload-urls", auth=True, method="GET")

    def upload_source(self, put_url, headers, source_bytes):
        if not isinstance(headers, dict) or any(k.lower() == "authorization" for k in headers):
            raise ValueError("Invalid signed upload headers")
        self._request(
            validate_https_url(put_url),
            auth=False,
            payload=source_bytes,
            method="PUT",
            headers=headers,
            timeout=UPLOAD_TIMEOUT,
        )

    def launch_transform(self, task_id, launch_payload):
        safe_id = quote(task_id, safe="")
        return self._request(
            f"{self.api_base}/transforms/{safe_id}/launch",
            auth=True,
            payload=launch_payload,
            method="POST",
        )

    def get_transform(self, task_id):
        safe_id = quote(task_id, safe="")
        return self._request(f"{self.api_base}/transforms/{safe_id}", auth=True, method="GET")

    def observe_transform(self, task_id):
        safe_id = quote(task_id, safe="")
        return self._request(f"{self.api_base}/transforms/{safe_id}/observation", auth=True, method="GET")

    def get_download_urls(self, task_id, filename=None):
        safe_id = quote(task_id, safe="")
        url = f"{self.api_base}/transforms/{safe_id}/download-urls"
        if filename:
            url += f"?filename={quote(filename, safe='')}"
        return self._request(url, auth=True, method="GET")

    def download_result(self, get_url):
        return self._request(validate_https_url(get_url), auth=False, method="GET", timeout=DOWNLOAD_TIMEOUT)

    def _resolve_complete_download_url(self, task_id, dl_urls=None):
        """Return the signed GET URL only when full-file download access is granted.

        Never silently download a clipped ``limited`` preview into the user's
        Calibre library, and surface a clear credit-top-up message for both
        ``limited`` and ``blocked`` download responses.
        """
        fetched = False
        for _ in range(2):
            if not isinstance(dl_urls, dict) or ("access" not in dl_urls and not dl_urls.get("get_url")):
                if fetched:
                    break
                dl_urls = self.get_download_urls(task_id)
                fetched = True

            access = dl_urls.get("access") if isinstance(dl_urls, dict) else None
            if access in ("limited", "blocked"):
                task_url = task_web_url(task_id)
                raise PDFCraftApiError(
                    402,
                    (
                        f"Conversion finished on PDF Craft (task {task_id}), but full download is restricted "
                        f"(access: {access}) due to credit balance or free-trial length limits. "
                        f"No partial file was imported into Calibre. Top up credits at {RECHARGE_URL} "
                        f"and download the finished file from {task_url} without re-running the conversion."
                    ),
                    code="DOWNLOAD_ACCESS_RESTRICTED",
                )
            if access is not None and access != "complete":
                raise PDFCraftApiError(
                    502,
                    f"Unexpected download access status ({access!r}) for task {task_id}.",
                    code="UNEXPECTED_DOWNLOAD_ACCESS",
                )

            get_url = dl_urls.get("get_url") if isinstance(dl_urls, dict) else None
            if get_url:
                return validate_https_url(get_url)
            if fetched:
                break
            dl_urls = self.get_download_urls(task_id)
            fetched = True

        return validate_https_url(None)

    def _download_completed_artifact(self, task_id, initial_dl_urls, *, check_cancel, max_attempts=DOWNLOAD_MAX_ATTEMPTS):
        """Download a succeeded transform artifact with retries and non-destructive recovery guidance."""
        dl_urls = initial_dl_urls
        delay = POLL_INITIAL
        last_err = None

        for attempt in range(1, max(1, max_attempts) + 1):
            check_cancel()
            try:
                get_url = self._resolve_complete_download_url(task_id, dl_urls)
                try:
                    return self.download_result(get_url)
                except PDFCraftApiError as dl_err:
                    if dl_err.status == 403:
                        last_err = dl_err
                        if attempt >= max_attempts:
                            break
                        dl_urls = None
                        check_cancel()
                        self._sleep(delay)
                        delay = min(POLL_MAX, delay * 1.5)
                        continue
                    raise
            except PDFCraftApiError as err:
                code_upper = (err.code or "").upper()
                retryable = err.status in RETRYABLE_STATUS and code_upper != "UNEXPECTED_DOWNLOAD_ACCESS"
                if not retryable:
                    raise
                last_err = err
                if attempt >= max_attempts:
                    break
                wait_s = _parse_retry_after(err.retry_after, delay)
                dl_urls = None  # Refresh signed URL on next attempt
                check_cancel()
                self._sleep(wait_s)
                delay = min(POLL_MAX, delay * 1.5)
            except (URLError, OSError, http.client.HTTPException) as err:
                last_err = err
                if attempt >= max_attempts:
                    break
                dl_urls = None
                check_cancel()
                self._sleep(delay)
                delay = min(POLL_MAX, delay * 1.5)

        task_url = task_web_url(task_id)
        if isinstance(last_err, PDFCraftApiError):
            msg_text = str(last_err)
            detail = msg_text if msg_text.startswith(f"HTTP {last_err.status}") else f"HTTP {last_err.status}: {msg_text}"
            status = last_err.status
        else:
            detail = str(last_err)
            status = 502
        raise PDFCraftApiError(
            status,
            (
                f"Conversion finished on PDF Craft (task {task_id}), but downloading the result failed "
                f"({detail}). Your credits were already applied to this completed task; please download "
                f"it from {task_url} instead of running the conversion again."
            ),
            code="DOWNLOAD_FAILED",
        )

    def _raise_terminal_task_error(self, task_id, status, obs):
        """Fetch full transform details on terminal failure since observation omits resource.error."""
        err_info = None
        try:
            resource = self.get_transform(task_id)
            if isinstance(resource, dict) and isinstance(resource.get("error"), dict):
                err_info = resource["error"]
        except (PDFCraftApiError, URLError, ValueError):
            pass

        if err_info is None and isinstance(obs.get("error"), dict):
            err_info = obs["error"]

        err_code = err_info.get("code") if isinstance(err_info, dict) and isinstance(err_info.get("code"), str) else status.upper()
        err_msg = err_info.get("message") if isinstance(err_info, dict) and isinstance(err_info.get("message"), str) else None
        code_upper = err_code.upper()
        if code_upper == "BALANCE_EXHAUSTED":
            http_status = 402
        elif code_upper in ("ENCRYPTED_SOURCE_FILE", "INVALID_SOURCE_FILE"):
            http_status = 422
        else:
            http_status = 500
        raise PDFCraftApiError(
            http_status,
            err_msg or f"Task {task_id} ended with status '{status}'. Check {task_web_url(task_id)} for details.",
            code=err_code,
        )

    def convert_bytes(
        self,
        source_bytes,
        *,
        input_format,
        output_format,
        input_filename=None,
        target_language=None,
        rendering_mode="bilingual",
        refinement="disabled",
        translation_prompt=None,
        progress_cb=None,
        cancel_check=None,
        timeout_seconds=1800,
    ):
        """Run end-to-end conversion and return (task_id, result_bytes)."""
        launch_payload = build_launch_payload(
            input_format=input_format,
            output_format=output_format,
            target_language=target_language,
            rendering_mode=rendering_mode,
            refinement=refinement,
            translation_prompt=translation_prompt,
        )

        def check_cancel():
            if cancel_check and cancel_check():
                raise CancelledError("Cancelled by user")

        def report(pct, text):
            if progress_cb:
                progress_cb(pct, text)

        deadline = time.monotonic() + timeout_seconds
        check_cancel()
        report(5, "Creating PDF Craft task...")
        created = self.create_transform(input_format=input_format.lower(), input_filename=input_filename)
        task_id = created.get("uuid")
        if not isinstance(task_id, str) or not task_id:
            raise ValueError("PDF Craft API did not return a valid task UUID")

        check_cancel()
        report(12, "Requesting upload URL...")
        upload = self.get_upload_urls(task_id)
        if "put_url" in upload:
            report(18, "Uploading book to PDF Craft...")
            self.upload_source(upload["put_url"], upload.get("headers", {}), source_bytes)

        check_cancel()
        report(25, "Launching conversion...")
        self.launch_transform(task_id, launch_payload)

        delay = POLL_INITIAL
        while True:
            check_cancel()
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Conversion timed out while task {task_id} is still running. "
                    f"You can check progress or download it later at {task_web_url(task_id)} without re-running."
                )

            try:
                obs = self.observe_transform(task_id)
            except PDFCraftApiError as err:
                if err.status not in RETRYABLE_STATUS:
                    raise
                wait_s = _parse_retry_after(err.retry_after, delay)
                self._sleep(wait_s)
                delay = min(POLL_MAX, delay * 1.5)
                continue
            except URLError:
                self._sleep(delay)
                delay = min(POLL_MAX, delay * 1.5)
                continue

            status = obs.get("status")
            if status == "succeeded":
                report(94, "Downloading converted file...")
                data = self._download_completed_artifact(
                    task_id,
                    obs.get("download_urls"),
                    check_cancel=check_cancel,
                )
                report(100, "Done")
                return task_id, data

            if status in ("failed", "cancelled"):
                self._raise_terminal_task_error(task_id, status, obs)

            # Compute friendly progress from observation
            prog = obs.get("progress") or {}
            if prog.get("queued"):
                report(28, "Queued on PDF Craft...")
            else:
                stage = prog.get("stage") or "processing"
                c_pages = prog.get("completed_pages")
                t_pages = prog.get("total_pages")
                c_words = prog.get("completed_words")
                t_words = prog.get("total_words")
                if isinstance(c_pages, int) and isinstance(t_pages, int) and t_pages > 0:
                    ratio = min(1.0, c_pages / float(t_pages))
                    pct = 30 + int(ratio * 60)
                    report(pct, f"{stage.capitalize()} ({c_pages}/{t_pages} pages)...")
                elif isinstance(c_words, int) and isinstance(t_words, int) and t_words > 0:
                    ratio = min(1.0, c_words / float(t_words))
                    pct = 30 + int(ratio * 60)
                    report(pct, f"{stage.capitalize()} ({c_words}/{t_words} words)...")
                else:
                    report(45, f"Processing ({stage})...")

            self._sleep(delay)
            delay = min(POLL_MAX, delay * 1.35)
