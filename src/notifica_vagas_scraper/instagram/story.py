"""Story do Instagram a partir da capa de um post do feed (1 por dia, publicado junto com o carrossel).

A API de conteúdo só aceita 1 imagem por Story (sem carrossel, legenda ou figurinha de link), então o Story é o
slide 1 do post, centralizado numa tela 9:16 sobre o próprio slide borrado.
"""

from __future__ import annotations

import io

from PIL import Image, ImageEnhance, ImageFilter

LARGURA, ALTURA = 1080, 1920


def montar_story(slide_png: bytes) -> bytes:
    """Devolve um PNG 1080x1920: slide em largura total no centro, fundo = o mesmo slide ampliado, borrado e escurecido."""
    slide = Image.open(io.BytesIO(slide_png)).convert("RGB")
    fundo = slide.resize((round(slide.width * ALTURA / slide.height), ALTURA), Image.LANCZOS)
    esq = (fundo.width - LARGURA) // 2
    fundo = fundo.crop((esq, 0, esq + LARGURA, ALTURA)).filter(ImageFilter.GaussianBlur(40))
    fundo = ImageEnhance.Brightness(fundo).enhance(0.55)
    frente = slide.resize((LARGURA, round(slide.height * LARGURA / slide.width)), Image.LANCZOS)
    fundo.paste(frente, (0, (ALTURA - frente.height) // 2))
    saida = io.BytesIO()
    fundo.save(saida, "PNG", optimize=True)
    return saida.getvalue()
