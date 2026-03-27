"""
app.py — бэкенд для анализа c/c++ файлов
запуск: python app.py
зависимости: pip install fastapi uvicorn python-multipart
"""

import os
import re
import uuid
import shutil
from pathlib import Path
from datetime import datetime

from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
import uvicorn

# --- конфигурация ---
UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

# допустимые расширения c/c++ файлов
C_EXTENSIONS = {".c", ".cpp", ".h", ".hpp", ".cc", ".cxx", ".hxx"}

app = FastAPI(title="C/C++ File Analyzer")


# --- вспомогательные функции анализа ---

def is_c_file(filename: str) -> bool:
    """проверяет является ли файл c/c++ по расширению"""
    return Path(filename).suffix.lower() in C_EXTENSIONS


def count_lines(content: str) -> dict:
    """подсчитывает строки кода, комментарии и пустые строки"""
    lines = content.splitlines()
    total = len(lines)
    empty = 0
    comment = 0
    code = 0
    in_block_comment = False

    for line in lines:
        stripped = line.strip()

        if not stripped:
            empty += 1
            continue

        # обработка блочных комментариев /* ... */
        if in_block_comment:
            comment += 1
            if "*/" in stripped:
                in_block_comment = False
            continue

        if stripped.startswith("/*"):
            comment += 1
            if "*/" not in stripped[2:]:
                in_block_comment = True
            continue

        # однострочные комментарии //
        if stripped.startswith("//"):
            comment += 1
            continue

        code += 1

    return {
        "total_lines": total,
        "code_lines": code,
        "comment_lines": comment,
        "empty_lines": empty,
    }


def extract_functions(content: str) -> list:
    """извлекает сигнатуры функций из c/c++ кода"""
    # паттерн: тип возврата + имя + аргументы + открывающая фигурная скобка
    pattern = re.compile(
        r"^\s*(?:(?:static|inline|extern|virtual|explicit|constexpr|const)\s+)*"
        r"(?:[\w\*\&:<>]+\s+)+?"
        r"([\w~]+)\s*\(([^)]*)\)\s*(?:const\s*)?(?:override\s*)?(?:noexcept\s*)?\s*\{",
        re.MULTILINE,
    )

    found = []
    seen = set()
    # ключевые слова, которые не являются именами функций
    keywords = {"if", "for", "while", "switch", "catch", "else", "do"}

    for match in pattern.finditer(content):
        name = match.group(1)
        params = match.group(2).strip()
        if name in keywords:
            continue
        sig = f"{name}({params})"
        if sig not in seen:
            seen.add(sig)
            found.append(sig)

    return found


def extract_includes(content: str) -> list:
    """извлекает директивы #include"""
    pattern = re.compile(r'^\s*#include\s*([<"].*?[>"])', re.MULTILINE)
    return [m.group(1) for m in pattern.finditer(content)]


def extract_defines(content: str) -> list:
    """извлекает директивы #define"""
    pattern = re.compile(r"^\s*#define\s+(\w+(?:\([^)]*\))?)", re.MULTILINE)
    return [m.group(1) for m in pattern.finditer(content)]


def extract_classes(content: str) -> list:
    """извлекает имена классов и структур"""
    pattern = re.compile(r"^\s*(?:class|struct)\s+([\w]+)\s*[:{]", re.MULTILINE)
    return list({m.group(1) for m in pattern.finditer(content)})


def read_file_content(file_path: Path) -> str | None:
    """пробует прочитать файл в разных кодировках, возвращает None если не удалось"""
    for encoding in ("utf-8", "cp1251", "latin-1"):
        try:
            return file_path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return None


def analyze_file(file_path: Path, filename: str) -> dict:
    """основная функция анализа файла — возвращает словарь с результатами"""
    stat = file_path.stat()

    result = {
        "success": True,
        "file_name": filename,
        "file_size": stat.st_size,
        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
        "is_c_file": is_c_file(filename),
        "extension": Path(filename).suffix.lower(),
    }

    content = read_file_content(file_path)

    if content is None:
        result["warning"] = "не удалось прочитать файл — возможно бинарный"
        result["content_preview"] = ""
        return result

    if result["is_c_file"]:
        # полный анализ для c/c++ файлов
        result.update(count_lines(content))
        result["functions"] = extract_functions(content)
        result["includes"] = extract_includes(content)
        result["defines"] = extract_defines(content)
        result["classes"] = extract_classes(content)
    else:
        result["warning"] = "файл не является c/c++ — базовый просмотр"

    # превью первых 200 строк
    lines = content.splitlines()
    result["content_preview"] = "\n".join(lines[:200])
    result["total_lines_in_file"] = len(lines)

    return result


# --- маршруты API ---

@app.get("/", response_class=HTMLResponse)
async def index():
    """возвращает главную страницу интерфейса"""
    html_path = Path("index.html")
    if html_path.exists():
        return HTMLResponse(html_path.read_text(encoding="utf-8"))
    raise HTTPException(status_code=404, detail="index.html не найден")


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    """загружает файл на сервер и возвращает его id"""
    if not file.filename:
        raise HTTPException(status_code=400, detail="имя файла пустое")

    file_id = str(uuid.uuid4())
    safe_name = Path(file.filename).name
    # сохраняем файл как uuid_оригинальноеимя
    dest = UPLOAD_DIR / f"{file_id}_{safe_name}"

    try:
        with dest.open("wb") as f:
            shutil.copyfileobj(file.file, f)
    finally:
        await file.close()

    return JSONResponse({
        "success": True,
        "file_id": file_id,
        "file_name": safe_name,
        "file_size": dest.stat().st_size,
    })


@app.get("/api/analyze/{file_id}")
async def analyze(file_id: str):
    """анализирует загруженный файл по его id"""
    matches = list(UPLOAD_DIR.glob(f"{file_id}_*"))
    if not matches:
        raise HTTPException(status_code=404, detail="файл не найден")

    file_path = matches[0]
    # восстанавливаем оригинальное имя: убираем префикс uuid_
    original_name = file_path.name[len(file_id) + 1:]

    result = analyze_file(file_path, original_name)
    return JSONResponse(result)


@app.get("/api/files")
async def list_files():
    """возвращает список всех загруженных файлов, сортированных по дате"""
    files = []
    for f in sorted(UPLOAD_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not f.is_file():
            continue
        # парсим uuid из имени файла
        parts = f.name.split("_", 1)
        if len(parts) != 2:
            continue
        file_id, original_name = parts
        stat = f.stat()
        files.append({
            "id": file_id,
            "name": original_name,
            "size": stat.st_size,
            "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
            "is_c": is_c_file(original_name),
            "extension": Path(original_name).suffix.lower(),
        })

    return JSONResponse({"success": True, "files": files})


@app.delete("/api/files/{file_id}")
async def delete_file(file_id: str):
    """удаляет файл по id"""
    matches = list(UPLOAD_DIR.glob(f"{file_id}_*"))
    if not matches:
        raise HTTPException(status_code=404, detail="файл не найден")

    matches[0].unlink()
    return JSONResponse({"success": True})


@app.get("/api/download/{file_id}")
async def download_file(file_id: str):
    """отдаёт файл для скачивания"""
    matches = list(UPLOAD_DIR.glob(f"{file_id}_*"))
    if not matches:
        raise HTTPException(status_code=404, detail="файл не найден")

    file_path = matches[0]
    original_name = file_path.name[len(file_id) + 1:]
    return FileResponse(file_path, filename=original_name)


@app.get("/api/health")
async def health():
    """проверка работоспособности сервера"""
    return JSONResponse({
        "status": "ok",
        "uploads_dir": str(UPLOAD_DIR.resolve()),
        "files_count": sum(1 for f in UPLOAD_DIR.iterdir() if f.is_file()),
    })


if __name__ == "__main__":
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
