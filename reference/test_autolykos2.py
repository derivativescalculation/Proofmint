"""Ergo's official Autolykos v2 vectors (AutolykosPowSchemeSpec.scala). Run: python -m pytest reference"""
from reference.autolykos2 import calc_n_ergo, hit


def test_calc_n_vectors():
    assert calc_n_ergo(600 * 1024) == 70464240
    assert calc_n_ergo(650 * 1024) == 73987410
    assert calc_n_ergo(700000) == 73987410
    assert calc_n_ergo(788400) == 81571035
    assert calc_n_ergo(1051200) == 104107290
    assert calc_n_ergo(4198400) == 2143944600
    assert calc_n_ergo(600000) == 1 << 26


def test_hit_vector_height_614400():
    msg = bytes.fromhex("548c3e602a8f36f8f2738f5f643b02425038044d98543a51cabaa9785e7e864f")
    nonce = bytes.fromhex("0000000000003105")
    n = calc_n_ergo(614400)
    assert n == 70464240
    expected = int("0002fcb113fe65e5754959872dfdbffea0489bf830beb4961ddc0e9e66a1412a", 16)
    assert hit(msg, nonce, 614400, n) == expected
