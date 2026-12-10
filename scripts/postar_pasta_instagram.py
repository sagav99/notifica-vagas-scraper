"""Publica no Instagram um carrossel já pronto (slide-N.png + legenda.txt), sem vaga e sem gravar em `posts_instagram`.

Uso (workflow postar-pasta-instagram.yml): python scripts/postar_pasta_instagram.py <pasta> [--dry-run] [--so-story] [--sem-story]
--so-story: publica só o Story (slide 1 em 9:16), sem refazer o carrossel (post que já saiu no feed).
Serve para posts que não são de uma vaga (ex.: carrossel do resumo semanal de sábado/domingo).
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from notifica_vagas_scraper.instagram.publicar import hospedar_imagem, publicar_carrossel_no_instagram, publicar_story_no_instagram
from notifica_vagas_scraper.instagram.story import montar_story


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print("uso: postar_pasta_instagram.py <pasta> [--dry-run]", file=sys.stderr)
        return 2
    pasta = Path(args[0])
    pngs = sorted(pasta.glob("slide-*.png"))
    legenda = (pasta / "legenda.txt").read_text(encoding="utf-8").strip()
    if not pngs:
        print(f"Nenhum slide-*.png em {pasta}", file=sys.stderr)
        return 1
    print(f"{len(pngs)} slides em {pasta}")
    if "--dry-run" in sys.argv:
        print(legenda)
        return 0
    if "--so-story" in sys.argv:
        with tempfile.TemporaryDirectory() as tmp:
            caminho = Path(tmp) / "story.png"
            pronto = pasta / "story.png"  # imagem já em 1080x1920: vai como está, sem a moldura borrada
            caminho.write_bytes(pronto.read_bytes() if pronto.exists() else montar_story(pngs[0].read_bytes()))
            url = hospedar_imagem(caminho, f"story-{pasta.name}.png")
        print(f"Publicado (story): media {publicar_story_no_instagram(url)}")
        return 0
    urls = [hospedar_imagem(png, f"{pasta.name}-{i}.png") for i, png in enumerate(pngs, start=1)]
    print(f"Publicado (carrossel): media {publicar_carrossel_no_instagram(urls, legenda)}")
    if "--sem-story" not in sys.argv:  # usuário, 2026-12-09: todo post vai também para o Story (capa em 9:16); falha aqui nunca desfaz o post do feed
        try:
            with tempfile.TemporaryDirectory() as tmp:
                caminho = Path(tmp) / "story.png"
                caminho.write_bytes(montar_story(pngs[0].read_bytes()))
                url = hospedar_imagem(caminho, f"story-{pasta.name}.png")
            print(f"Publicado (story): media {publicar_story_no_instagram(url)}")
        except Exception as e:  # noqa: BLE001
            print(f"AVISO: o post saiu, mas o Story falhou: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
