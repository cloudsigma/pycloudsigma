from .conf import config
from .generic import GenericClient
from .resource import Drive, ResourceBase, _upload_session
import os
import math
import random
import requests
import time
import threading
import queue
import datetime
from builtins import range
from builtins import str
from future import standard_library
standard_library.install_aliases()


class UploadError(Exception):
    """Upload failed, was cancelled, or exceeded its operation budget."""


class _UploadWorkers:
    """Finite worker pool shared by the two distinct upload protocols."""

    def _configure_workers(self, cancel_event, deadline):
        if any(not isinstance(n, int) or n < 1 for n in (self.n_threads, self.chunk_size)):
            raise ValueError('n_threads and chunk_size must be positive integers')
        if deadline is not None and not math.isfinite(deadline):
            raise ValueError('deadline must be finite')
        self.deadline = deadline
        self.cancel_event = cancel_event if cancel_event is not None else threading.Event()
        self._stop = threading.Event()
        self._worker_error = None
        self._error_lock = threading.Lock()
        self._workers = []

    def _remaining(self, seconds):
        if self.cancel_event.is_set() or self._stop.is_set():
            raise UploadError('Upload cancelled')
        if self.deadline is not None:
            seconds = min(seconds, self.deadline - time.monotonic())
            if seconds <= 0:
                raise UploadError('Upload deadline exceeded')
        return seconds

    def _begin_upload(self):
        self._stop.clear()
        self._remaining(1)
        self._worker_error = None
        self.queue = queue.Queue()
        self.uploaded_size = 0
        self._workers = []

    def _run_workers(self, interval):
        self.enqueue_chunks()
        try:
            for _ in range(self.n_threads):
                if self._stop.is_set():
                    break
                worker = threading.Thread(target=self.upload_enqueued, daemon=True)
                worker.start()
                self._workers.append(worker)
            next_report = time.monotonic()
            while not self._stop.is_set() and any(w.is_alive() for w in self._workers):
                if time.monotonic() >= next_report:
                    self.report_progress()
                    next_report = time.monotonic() + interval
                self._stop.wait(min(0.1, interval))
                if self.cancel_event.is_set():
                    break
        finally:
            self._stop.set()
            for worker in self._workers:
                worker.join()
            self._stop.clear()
        if self._worker_error is not None:
            raise self._worker_error
        if self.cancel_event.is_set():
            raise UploadError('Upload cancelled')
        self.report_progress()

    def upload_enqueued(self):
        while not self._stop.is_set():
            try:
                chunk = self.queue.get_nowait()
            except queue.Empty:
                return
            try:
                self._remaining(1)
                self._process_chunk(*chunk)
            except Exception as exc:
                with self._error_lock:
                    if self._worker_error is None:
                        self._worker_error = exc
                self._stop.set()
            finally:
                self.queue.task_done()


class Upload(_UploadWorkers, ResourceBase):
    resource_name = 'initupload'

    def __init__(
            self,
            image_path,
            drive_uuid=None,
            chunk_size=5 * 1024 ** 2,
            n_threads=4,
            drive_name=None,
            drive_media='disk',
            progress_callback=None,
            progress_report_interval=1,
            generic_client_kwargs=None,
            request_timeout=30,
            max_attempts=3,
            retry_delay=0.25,
            deadline=None,
            cancel_event=None
    ):
        """
        A python implementation of the resummable.js protocol.

        :param image_path:
            An absolute path to the drive image to be uploaded
        :param drive_uuid:
            If given will try to resume the upload to the given drive uuid
        :param chunk_size:
            The size of the chunk in bytes. Default is 5MB.
        :param n_threads:
            Number of parallel upload threads. Default is 4.
        :param drive_name
            The name of the uploaded drive. If not givent it will be set to
            Upload_<current date time>
        :param drive_media:
                The media of the uploaded drive.
                 If not givent it will be set to "disk"
        :param progress_callback:
            A callback to be called every *progress_report_interval* second
            with the current progress.
            progress_callback(self.uploaded_size, self.file_size)
        :param progress_report_interval:
            Seconds between *progress_callback* calls. Default is 1 second.
        :param generic_client_kwargs:
            GenericClient options. Only Basic or no authentication, with
            SDK-owned sessions and trust_env=False, are supported.
        :return:
        """
        self.chunk_size = chunk_size
        self.n_threads = n_threads
        self._configure_workers(cancel_event, deadline)
        self._remaining(1)
        # Resolve and pin the mode *before* constructing either client:
        # session construction can log in with OTP; Digest can replay a POST.
        options = dict(generic_client_kwargs or {})
        if options.get('login_method') is None:
            options['login_method'] = config.get('login_method', GenericClient.LOGIN_METHOD_BASIC)
        if options['login_method'] not in (GenericClient.LOGIN_METHOD_BASIC, GenericClient.LOGIN_METHOD_NONE):
            raise ValueError('resumable upload supports only basic or none authentication')
        if (config.get('client') or options.get('session') is not None
                or options.get('trust_env', False) is not False):
            raise ValueError('resumable upload requires the default client, SDK-owned sessions and trust_env=False')
        self.generic_client_kwargs = options
        self.drive_uuid = drive_uuid
        self._drive_size = None
        self.image_path = image_path
        self.file_size = os.path.getsize(self.image_path)
        self.create_data = {
            'name': drive_name or 'Upload_{:%Y-%m-%d %H:%M:%S}'.format(
                datetime.datetime.utcnow()),
            'media': drive_media,
            'size': self.file_size
        }
        self.queue = queue.Queue()
        self.finished = False
        self.progress_lock = threading.RLock()
        self.uploaded_size = 0
        self.progress_callback = progress_callback
        if not math.isfinite(progress_report_interval) or progress_report_interval <= 0:
            raise ValueError('progress_report_interval must be positive and finite')
        self.progress_report_interval = progress_report_interval
        if (not math.isfinite(request_timeout) or request_timeout <= 0
                or not isinstance(max_attempts, int) or max_attempts < 1
                or not math.isfinite(retry_delay) or retry_delay < 0):
            raise ValueError('request_timeout and max_attempts must be positive; retry_delay cannot be negative')
        self.request_timeout = request_timeout
        self.max_attempts = max_attempts
        self.retry_delay = retry_delay
        self._remaining(1)
        super(Upload, self).__init__(**options)
        self.dc = Drive(**options)

    @property
    def remote_size(self):
        if self._drive_size:
            return self._drive_size

        self._remaining(1)
        drive = self.dc.get(self.drive_uuid)
        self._drive_size = drive['size']

        return self._drive_size

    def upload(self):
        self._begin_upload()
        if not self.drive_uuid:
            drive = self.create(self.create_data)
            self.drive_uuid = drive['uuid']

        self._remaining(1)
        if self.remote_size != self.file_size:
            raise ValueError(
                'File {} has different size from remote drive {}:'
                ' {} != {}'.format(
                    self.image_path,
                    self.drive_uuid,
                    self.file_size,
                    self.remote_size
                )
            )

        self._run_workers(self.progress_report_interval)

    def retry(self):
        self.uploaded_size = 0
        self.upload()

    def file_chunks(self):
        """
        Yields tuples (chunk_number, chunk_offset, real_chunk_size).

        ``chunk_number`` is the number of the chunk. Numbering starts from 1.
        ``chunk_offset`` can be used to seek in the file.
        ``real_chunk_size`` is necessary because the last chunk is bigger

        :return: yields (chunk_number, chunk_offset, real_chunk_size) tuples
        """
        n_chunks = self.file_size // self.chunk_size
        if n_chunks > 0:
            # excludes last chunk and starts from 1. last chunk is bigger
            for chunk in range(n_chunks - 1):
                offset = chunk * self.chunk_size
                yield chunk + 1, offset, self.chunk_size

            last_chunk = n_chunks - 1
            last_offset = last_chunk * self.chunk_size
            last_chunk_size = self.file_size - last_offset

            yield last_chunk + 1, last_offset, last_chunk_size
        else:  # chunk size bigger than file size
            yield 1, 0, self.file_size

    def enqueue_chunks(self):
        for chunk_number, chunk_offset, real_chunk_size in self.file_chunks():
            self._remaining(1)
            self.queue.put((chunk_number, chunk_offset, real_chunk_size))

    def _process_chunk(self, number, offset, size):
        self.upload_chunk(number, offset, size)
        self.update_progress(size)

    def upload_chunk(self, chunk_number, chunk_offset, real_chunk_size):
        url = self.c._get_full_url('/drives/{}/upload/'.format(self.drive_uuid))
        name = os.path.basename(self.image_path)
        fields = {
            'resumableChunkNumber': str(chunk_number),
            'resumableChunkSize': str(self.chunk_size),
            'resumableTotalSize': str(self.file_size),
            'resumableIdentifier': name,
            'resumableFilename': name,
        }
        kwargs = self.c._get_req_args()
        # Preserve the client's auth, explicit proxies and response hooks, but
        # let Requests choose the multipart boundary and use the chunk budget.
        del kwargs['headers']['content-type']
        sent = False
        for attempt in range(1, self.max_attempts + 1):
            try:
                with _upload_session() as session:
                    kwargs['timeout'] = self._remaining(self.request_timeout)
                    probe = session.get(url, params=fields, **kwargs)
                if 200 <= probe.status_code < 300:
                    return
                if probe.status_code != 404:
                    raise UploadError('Chunk probe failed with status {}'.format(probe.status_code))
                if sent:
                    # A missing probe does not guarantee the earlier POST is not in flight.
                    raise UploadError('Chunk {} delivery uncertain; resume explicitly'.format(chunk_number))
                with open(self.image_path, 'rb') as image:
                    image.seek(chunk_offset)
                    data = image.read(real_chunk_size)
                if len(data) != real_chunk_size:
                    raise UploadError('Image truncated during upload')
                sent = True
                with _upload_session() as session:
                    kwargs['timeout'] = self._remaining(self.request_timeout)
                    response = session.post(url, files=list(fields.items()) + [('file', data)], **kwargs)
                if not 200 <= response.status_code < 300:
                    raise UploadError('Wrong status {} returned for request {}:{}:{}'.format(
                        response.status_code, chunk_number, chunk_offset, real_chunk_size))
                return
            except (requests.Timeout, requests.ConnectionError):
                if attempt == self.max_attempts:
                    raise UploadError('Chunk {} failed after {} attempts; delivery uncertain'.format(
                        chunk_number, attempt)) from None
                delay = random.uniform(0, self.retry_delay * attempt)
                until = time.monotonic() + delay
                while delay > 0:
                    self._stop.wait(self._remaining(min(0.1, delay)))
                    delay = until - time.monotonic()
            except requests.RequestException:
                raise UploadError('Chunk {} request failed'.format(chunk_number)) from None

    def update_progress(self, uploaded_size):
        self.progress_lock.acquire()
        self.uploaded_size += uploaded_size
        self.progress_lock.release()

    def report_progress(self):
        if self.progress_callback:
            self.progress_callback(self.uploaded_size, self.file_size)
