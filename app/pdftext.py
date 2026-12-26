"""Extract text from one PDF, in a separate process with limits. Usage: python -m app.pdftext FILE"""
import sys


def main(path):
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (800_000_000, 800_000_000))
        resource.setrlimit(resource.RLIMIT_CPU, (50, 50))
    except (ImportError, ValueError, OSError):
        pass
    from pypdf import PdfReader
    reader = PdfReader(path)
    pages, left = [], 1_000_000
    for page in reader.pages[:200]:
        pages.append((page.extract_text() or "")[:left])
        left -= len(pages[-1])
        if left <= 0:
            break
    sys.stdout.buffer.write("\n".join(pages).encode("utf-8", "replace"))


if __name__ == "__main__":
    main(sys.argv[1])
