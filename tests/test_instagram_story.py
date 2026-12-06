import io

from PIL import Image

from notifica_vagas_scraper.instagram.story import ALTURA, LARGURA, montar_story


def test_montar_story_vira_9x16_com_slide_no_centro():
    origem = Image.new("RGB", (1080, 1350), (255, 0, 0))
    buf = io.BytesIO()
    origem.save(buf, "PNG")
    saida = Image.open(io.BytesIO(montar_story(buf.getvalue())))
    assert saida.size == (LARGURA, ALTURA)
    assert saida.getpixel((LARGURA // 2, ALTURA // 2)) == (255, 0, 0)  # slide intacto no centro
    assert saida.getpixel((5, 5)) != (255, 0, 0)  # topo é o fundo escurecido
