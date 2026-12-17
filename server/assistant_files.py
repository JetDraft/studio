"""Extract text and model-ready image previews from owned assistant attachments."""
import base64
import codecs
import io
import re
from zipfile import BadZipFile, ZipFile

import chardet
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from legacy_doc import ExtractionOptions, LegacyDocError, extract_text
from PIL import Image, ImageOps
from striprtf.striprtf import rtf_to_text

DOCUMENT_TYPES = {
    '.txt': 'text/plain',
    '.md': 'text/markdown',
    '.rtf': 'application/rtf',
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.doc': 'application/msword',
}
IMAGE_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp'}
DOCUMENT_BYTES = 32 * 1024 * 1024
DOCUMENT_CHARACTERS = 2_000_000
WORD_NAMESPACES = ('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}',
                   '{http://purl.oclc.org/ooxml/wordprocessingml/main}')


def document_part(text, offset, limit):
    part = text[offset:offset + limit]
    result = dict(text=part, offset=offset, characters=len(text))
    if offset + len(part) < len(text):
        result['nextOffset'] = offset + len(part)
    return result


def plain_text(data):
    for bom, encoding in ((codecs.BOM_UTF32_LE, 'utf-32'), (codecs.BOM_UTF32_BE, 'utf-32'),
                          (codecs.BOM_UTF16_LE, 'utf-16'), (codecs.BOM_UTF16_BE, 'utf-16')):
        if data.startswith(bom):
            return data.decode(encoding)
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        guess = chardet.detect(data[:65536])
        return data.decode(guess['encoding'] or 'cp1251')


def rtf_text(data):
    if data.startswith(codecs.BOM_UTF8):
        rtf = data.decode('utf-8-sig').lstrip()
    else:
        rtf = data.decode('latin-1').lstrip()
        # Literal ANSI bytes follow the same font and code page rules as RTF hex escapes.
        rtf = re.sub(r'[\x80-\xff]', lambda match: "\\'%02x" % ord(match[0]), rtf)
    if not rtf.startswith(r'{\rtf'):
        raise ValueError('Invalid RTF header')
    text = rtf_to_text(rtf)
    return text.encode('utf-16-le', errors='surrogatepass').decode('utf-16-le')


def word_xml_text(path):
    with ZipFile(path) as archive, archive.open('word/document.xml') as document:
        xml = document.read(DOCUMENT_BYTES + 1)
    if len(xml) > DOCUMENT_BYTES:
        raise ValueError('Word document XML exceeds the read limit')
    events = ElementTree.iterparse(io.BytesIO(xml), events=('start', 'end'), forbid_dtd=True)
    _, root = next(events)
    namespace = next((ns for ns in WORD_NAMESPACES if root.tag == ns + 'document'), None)
    if namespace is None:
        raise ValueError('Invalid Word document element')
    q = lambda name: namespace + name
    separators = {q('p'): '\n', q('tab'): '\t', q('br'): '\n', q('cr'): '\n',
                  q('noBreakHyphen'): '\u2011', q('softHyphen'): '\u00ad'}
    ignored = {q('del'), q('moveFrom')}
    skip = 0
    text = []
    for event, element in events:
        if event == 'start':
            if skip or element.tag in ignored:
                skip += 1
            continue
        if skip:
            skip -= 1
        elif element.tag == q('t') and element.text:
            text.append(element.text)
        elif element.tag in separators:
            text.append(separators[element.tag])
        element.clear()
    return ''.join(text).rstrip('\n')


def read_document(path):
    extension = path.suffix.lower()
    if extension not in DOCUMENT_TYPES:
        raise ValueError('Этот формат документа не поддерживается.')
    if path.stat().st_size > DOCUMENT_BYTES:
        raise ValueError('Документ больше 32 МБ.')
    try:
        if extension == '.docx':
            text = word_xml_text(path)
        else:
            data = path.read_bytes()
            if extension == '.rtf' or (extension == '.doc' and data.removeprefix(codecs.BOM_UTF8).lstrip().startswith(b'{\\rtf')):
                text = rtf_text(data)
            elif extension == '.doc':
                options = ExtractionOptions(max_file_bytes=DOCUMENT_BYTES)
                text = extract_text(data, options=options).text
            else:
                text = plain_text(data)
    except (BadZipFile, DefusedXmlException, ElementTree.ParseError, KeyError, LegacyDocError,
            LookupError, StopIteration, ValueError, RuntimeError, OSError) as error:
        raise ValueError(f'Не удалось прочитать {extension.upper()[1:]}. Проверьте формат и защиту файла.') from error
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if not text.strip() or '\x00' in text:
        raise ValueError('В документе нет читаемого текста.')
    if len(text) > DOCUMENT_CHARACTERS:
        raise ValueError('В документе больше 2 миллионов символов. Разделите его на части.')
    return text


def image_input(path):
    with Image.open(path) as source:
        source.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
        rgba = ImageOps.exif_transpose(source).convert('RGBA')
        image = Image.new('RGB', rgba.size, 'white')
        image.paste(rgba, mask=rgba.getchannel('A'))
        buffer = io.BytesIO()
        image.save(buffer, 'JPEG', quality=89)
    return dict(type='input_image', image_url='data:image/jpeg;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii'),
                detail='auto')
