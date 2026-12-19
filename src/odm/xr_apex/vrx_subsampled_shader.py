"""Adapt the v74 GLES compositor to Qualcomm's subsampled sampler rules."""

from hashlib import sha256


SHADER_OFFSET = 0x17AA18
SHADER_SIZE = 68417
LAYER_ANCHOR = "#define Layer LayersFS[layerIndex]\n"
HELPER = """
highp vec2 vrxGatherCoord(highp vec2 uv, highp vec2 offset) {
    highp vec4 dims = Layer.TextureDims;
    return (floor(uv * dims.xy - 0.5) + 0.5 + offset) * dims.zw;
}
#define VRX_GATHER_TAP(readTex, tex, uv, ch, x, y) readTex(tex, vrxGatherCoord((uv).xy, vec2(x, y)))[ch]
#define VRX_GATHER(readTex, tex, uv, ch) vec4(VRX_GATHER_TAP(readTex, tex, uv, ch, 0., 1.), VRX_GATHER_TAP(readTex, tex, uv, ch, 1., 1.), VRX_GATHER_TAP(readTex, tex, uv, ch, 1., 0.), VRX_GATHER_TAP(readTex, tex, uv, ch, 0., 0.))
"""


def replace_once(shader: str, old: str, new: str) -> str:
    """Check the donor source before substituting a preprocessor branch."""
    if shader.count(old) != 1:
        raise ValueError(f"Unexpected shader source around {old!r}")
    return shader.replace(old, new)


def adapt_subsampled_shader(binary: bytes) -> tuple[bytes, dict[str, object]]:
    """Keep subsampled allocation and replace unsupported lookups on those samplers."""
    stop = SHADER_OFFSET + SHADER_SIZE
    if binary[SHADER_OFFSET - 1] != 0 or binary[stop] != 0:
        raise ValueError("Expected the original NUL-terminated v74 shader template")
    original = binary[SHADER_OFFSET:stop]
    shader = original.decode("ascii")
    shader = replace_once(shader, LAYER_ANCHOR, LAYER_ANCHOR + HELPER)
    for index in range(4):
        layer = f"LAYER{index}"
        size_prefix = f"    #define {layer}_SIZE(tex, lod)"
        no_layer_size = f"{size_prefix} vec2(0.0)"
        texture_size = f"#else\n{size_prefix} textureSize( tex, lod )"
        existing_size = f"{no_layer_size}\n{texture_size}"
        # Subsampled textures have only the base level. TextureDims is already
        # used by the original filters for both dimensions and reciprocal dimensions.
        size = f"{no_layer_size}\n#elif defined({layer}_SUBSAMPLED)\n{size_prefix} (Layer.TextureDims.xy)"
        shader = replace_once(shader, existing_size, f"{size}\n{texture_size}")
        gather = f"    #define {layer}_GATHER(tex, coord, channel) vec4(0.0)\n"
        # textureGather orders its components as (i0,j1), (i1,j1), (i1,j0), (i0,j0).
        shader = replace_once(shader, gather, gather + f"#elif defined({layer}_SUBSAMPLED)\n"
                              f"    #define {layer}_GATHER(tex, coord, channel) "
                              f"VRX_GATHER({layer}_TEXTURE, tex, coord, channel)\n")

    # Keep both the address and explicit source length used by the native code.
    lines = shader.splitlines(keepends=True)
    excess = len(shader) - SHADER_SIZE
    continuation = False
    for index, line in enumerate(lines):
        if excess <= 0:
            break
        if not continuation:
            trim = min(excess, len(line) - len(line.lstrip(" \t")))
            lines[index] = line[trim:]
            excess -= trim
        continuation = line.rstrip("\r\n").endswith("\\")
    processed = "".join(lines).encode("ascii")
    if len(processed) > SHADER_SIZE:
        raise ValueError("The compatible shader must fit the original .rodata entry")
    replacement = processed.ljust(SHADER_SIZE, b" ")
    return binary[:SHADER_OFFSET] + replacement + binary[stop:], {
        "offset": hex(SHADER_OFFSET),
        "bytes": SHADER_SIZE,
        "original_sha256": sha256(original).hexdigest(),
        "adapted_sha256": sha256(replacement).hexdigest(),
    }


def preview_sampled_rgb(binary: bytes) -> tuple[bytes, dict[str, object]]:
    """Show untransformed layer-zero RGB through the donor's existing debug switch."""
    stop = SHADER_OFFSET + SHADER_SIZE
    if binary[SHADER_OFFSET - 1] != 0 or binary[stop] != 0:
        raise ValueError("Expected the original NUL-terminated v74 shader template")
    original = binary[SHADER_OFFSET:stop]
    shader = original.decode("ascii")
    show_alpha = (
        "    if (group_layerShowAlpha) {\n"
        "        highp vec3 texCoordForAlpha = TexCoordG;\n"
        "        ComputeTexCoords(texCoordForAlpha);\n"
        "        fragColor.rgb = LAYER0_TEXTURE( Layer0Color, texCoordForAlpha ).aaa;\n"
        "    }\n"
    )
    adaptation = (
        "    if (group_layerEnvironmentAdaptation) {\n"
        "        fragColor.rgb *= EnvironmentAdaptationFactor;\n"
        "    }\n"
    )
    # Keep the same source length and let both render targets follow the donor path.
    show_rgb = show_alpha.replace(".aaa;", ".rgb;")
    replacement = replace_once(shader, show_alpha + adaptation, adaptation + show_rgb).encode("ascii")
    return binary[:SHADER_OFFSET] + replacement + binary[stop:], {
        "property": "debug.oculus.showAlpha",
        "shader_offset": hex(SHADER_OFFSET),
        "shader_bytes": SHADER_SIZE,
        "original_sha256": sha256(original).hexdigest(),
        "preview_sha256": sha256(replacement).hexdigest(),
    }
