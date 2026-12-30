"""Stream one SQL dump from a Plesk database export into panel-owned staging."""
import zipfile
import zlib

MAX_SQL_BYTES = 2 * 1024 ** 3


def unpack_database(stream, destination):
    """Use a fixed output path. A full subscription or a files ZIP is a different input."""
    try:
        with zipfile.ZipFile(stream) as archive:
            files = [item for item in archive.infolist() if not item.is_dir()]
            if len(files) != 1 or not files[0].filename.lower().endswith('.sql'):
                raise ValueError('Select a Plesk database ZIP containing exactly one SQL file. '
                                 'Upload site files separately.')
            item = files[0]
            if item.flag_bits & 1:
                raise ValueError('Export the database without ZIP encryption.')
            if not 0 < item.file_size <= MAX_SQL_BYTES:
                raise ValueError('Select a nonempty SQL dump up to 2 GiB uncompressed.')
            written = 0
            with archive.open(item) as src, open(destination, 'wb') as out:
                while block := src.read(1024 * 1024):
                    written += len(block)
                    if written > MAX_SQL_BYTES:
                        raise ValueError('The SQL dump exceeds the 2 GiB limit.')
                    out.write(block)
            if written != item.file_size:
                raise ValueError('The SQL dump is incomplete. Export the database again.')
    except (zipfile.BadZipFile, NotImplementedError, EOFError, zlib.error) as exc:
        raise ValueError('Cannot read the database ZIP. Export it again or upload SQL.') from exc
