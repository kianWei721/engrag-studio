"""Linux 受控原文目录；上传名不会参与物理路径。"""

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from engrag.core.config import PROJECT_ROOT
from engrag.core.security import MAX_UPLOAD_BYTES


class StorageFailure(Exception):
    """向业务层报告安全分类，不携带正文。"""


@dataclass(frozen=True)
class BlobReceipt:
    key: str
    device: int
    inode: int


class SafeStorage:
    def __init__(self, root: Path) -> None:
        # Windows 不降级为存在竞态的路径检查，使用已批准的 Linux 运行环境。
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
            raise StorageFailure("当前文件存储需要 Linux 验证运行时")
        self.root = root
        self.root_fd = -1
        self.blobs_fd = -1
        self.lock_fd = -1
        try:
            self.root_fd = self._open_root(create=True)
            self.root_identity = self._identity(os.fstat(self.root_fd))
            self.lock_fd = self._regular_file(self.root_fd, ".instance.lock")
            import fcntl

            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.blobs_fd = self._child_dir(self.root_fd, "blobs", create=True)
            db_fd = self._regular_file(self.root_fd, "metadata.sqlite3")
            try:
                self.db_identity = self._identity(os.fstat(db_fd))
            finally:
                os.close(db_fd)
        except (OSError, ValueError, StorageFailure):
            self.close()
            raise StorageFailure("数据目录不可用、包含链接或已被其他实例占用") from None

    @staticmethod
    def _identity(value: os.stat_result) -> tuple[int, int]:
        return value.st_dev, value.st_ino

    @staticmethod
    def _child_dir(parent: int, name: str, *, create: bool) -> int:
        if create:
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)

    def _open_root(self, *, create: bool) -> int:
        relative = self.root.relative_to(PROJECT_ROOT)
        if not relative.parts or ".." in relative.parts:
            raise ValueError("数据目录必须是项目子目录")
        descriptor = os.open(PROJECT_ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in relative.parts:
                child = self._child_dir(descriptor, part, create=create)
                os.close(descriptor)
                descriptor = child
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    @staticmethod
    def _regular_file(parent: int, name: str) -> int:
        descriptor = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        value = os.fstat(descriptor)
        if not stat.S_ISREG(value.st_mode) or value.st_nlink != 1:
            os.close(descriptor)
            raise StorageFailure("受控文件不是独立普通文件")
        return descriptor

    @staticmethod
    def _blob_name(key: str) -> str:
        if not key.endswith(".blob"):
            raise StorageFailure("原文身份无效")
        identifier = key.removesuffix(".blob")
        try:
            valid = len(identifier) == 32 and UUID(identifier).hex == identifier
        except ValueError:
            valid = False
        if not valid:
            raise StorageFailure("原文身份无效")
        return key

    def verify_database_path(self) -> Path:
        descriptor = self._open_root(create=False)
        try:
            if self._identity(os.fstat(descriptor)) != self.root_identity:
                raise StorageFailure("数据目录身份发生变化")
            value = os.stat("metadata.sqlite3", dir_fd=descriptor, follow_symlinks=False)
            if (
                not stat.S_ISREG(value.st_mode)
                or value.st_nlink != 1
                or self._identity(value) != self.db_identity
            ):
                raise StorageFailure("数据库文件身份无效")
        finally:
            os.close(descriptor)
        return self.root / "metadata.sqlite3"

    def write_blob(self, key: str, data: bytes) -> BlobReceipt:
        name = self._blob_name(key)
        receipt = None
        descriptor = -1
        try:
            descriptor = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=self.blobs_fd,
            )
            value = os.fstat(descriptor)
            receipt = BlobReceipt(key, value.st_dev, value.st_ino)
            view = memoryview(data)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("原文写入未前进")
                view = view[written:]
            os.fsync(descriptor)
            os.fsync(self.blobs_fd)
            return receipt
        except OSError:
            if receipt is not None:
                try:
                    self.discard_owned(receipt)
                except (OSError, StorageFailure):
                    pass
            raise StorageFailure("原文保存失败") from None
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def discard_owned(self, receipt: BlobReceipt) -> None:
        name = self._blob_name(receipt.key)
        try:
            value = os.stat(name, dir_fd=self.blobs_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        if not stat.S_ISREG(value.st_mode) or self._identity(value) != (
            receipt.device,
            receipt.inode,
        ):
            raise StorageFailure("不能清理身份不匹配的原文")
        os.unlink(name, dir_fd=self.blobs_fd)
        os.fsync(self.blobs_fd)

    def blob_state(self, key: str) -> str:
        try:
            value = os.stat(self._blob_name(key), dir_fd=self.blobs_fd, follow_symlinks=False)
            return "present" if stat.S_ISREG(value.st_mode) else "unsafe"
        except FileNotFoundError:
            return "none"
        except (OSError, StorageFailure):
            return "unknown"

    def read_blob(self, key: str, expected_hash: str, expected_length: int) -> bytes:
        descriptor = -1
        try:
            descriptor = os.open(
                self._blob_name(key), os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.blobs_fd
            )
            value = os.fstat(descriptor)
            if not stat.S_ISREG(value.st_mode) or value.st_nlink != 1:
                raise StorageFailure("原文不是独立普通文件")
            result = bytearray()
            while len(result) <= MAX_UPLOAD_BYTES:
                part = os.read(descriptor, min(65536, MAX_UPLOAD_BYTES + 1 - len(result)))
                if not part:
                    break
                result.extend(part)
            if (
                len(result) != expected_length
                or hashlib.sha256(result).hexdigest() != expected_hash
            ):
                raise StorageFailure("原文完整性不匹配")
            return bytes(result)
        except OSError:
            raise StorageFailure("原文读取失败") from None
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def close(self) -> None:
        for name in ("blobs_fd", "lock_fd", "root_fd"):
            descriptor = getattr(self, name, -1)
            if descriptor >= 0:
                os.close(descriptor)
                setattr(self, name, -1)
