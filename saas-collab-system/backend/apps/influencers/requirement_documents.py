from io import BytesIO
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from rest_framework import serializers

from .models import InfluencerRequirementDocument


MAX_DOCUMENTS = 3
MAX_DOCUMENT_UPLOAD_BYTES = 3 * 1024 * 1024
OFFICE_PACKAGE_ROOTS = {
    ".docx": "word/document.xml",
    ".xlsx": "xl/workbook.xml",
    ".pptx": "ppt/presentation.xml",
}


def is_office_package(content, root):
    try:
        with ZipFile(BytesIO(content)) as package:
            parts = package.infolist()
            names = {part.filename.casefold() for part in parts}
            return (
                len(parts) <= 2048 and len(names) == len(parts)
                and sum(part.file_size for part in parts) <= 50 * 1024 * 1024
                and {"[content_types].xml", "_rels/.rels", root} <= names
                and not any(part.flag_bits & 1 or "vbaproject" in part.filename.casefold() for part in parts)
            )
    except (BadZipFile, OSError, ValueError):
        return False


def document_uploads(request, existing_count=0):
    uploads = request.FILES.getlist("documents")
    if "documents" in request.data and not uploads:
        raise serializers.ValidationError({"documents": "请选择要上传的文档。"})
    if existing_count + len(uploads) > MAX_DOCUMENTS or sum(file.size for file in uploads) > MAX_DOCUMENT_UPLOAD_BYTES:
        raise serializers.ValidationError({"documents": "每条需求最多 3 份文档，单次上传合计不超过 3 MB。"})
    documents = []
    for upload in uploads:
        name = "".join(char for char in PurePosixPath(upload.name.replace("\\", "/")).name if char.isprintable()).strip()
        suffix = PurePosixPath(name).suffix.lower()
        if not name or len(name) > 180 or suffix not in {".pdf", *OFFICE_PACKAGE_ROOTS}:
            raise serializers.ValidationError({"documents": "仅支持 PDF、DOCX、XLSX、PPTX，文件名最多 180 字。"})
        content = upload.read(MAX_DOCUMENT_UPLOAD_BYTES + 1)
        valid = (
            content.startswith(b"%PDF-") and b"%%EOF" in content[-2048:]
            if suffix == ".pdf" else is_office_package(content, OFFICE_PACKAGE_ROOTS[suffix])
        )
        if len(content) != upload.size or not content or not valid:
            raise serializers.ValidationError({"documents": "文档内容与格式不符，或文件无法读取。"})
        documents.append(InfluencerRequirementDocument(filename=name, size_bytes=len(content), content=content))
    return documents


def save_documents(requirement, documents):
    for document in documents:
        document.requirement = requirement
    InfluencerRequirementDocument.objects.bulk_create(documents)
