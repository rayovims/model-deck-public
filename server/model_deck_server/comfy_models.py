"""Built-in generation pipelines. These never read a user's saved workflows."""
import hashlib
import re


def choices(info, node, field):
    value = info.get(node, {}).get("input", {}).get("required", {}).get(field, [])
    if value and isinstance(value[0], list):
        return [v for v in value[0] if isinstance(v, str)]
    if len(value) > 1 and isinstance(value[1], dict):
        return [v for v in value[1].get("options", []) if isinstance(v, str)]
    return []


LTX_NODES = {"LTXAVTextEncoderLoader", "LTXVAudioVAELoader", "LTXVEmptyLatentAudio",
             "LTXVConcatAVLatent", "LTXVSeparateAVLatent", "LTXVAudioVAEDecode",
             "EmptyLTXVLatentVideo", "LTXVConditioning", "LTXVScheduler", "CFGGuider",
             "RandomNoise", "KSamplerSelect", "SamplerCustomAdvanced", "VAEDecodeTiled",
             "CreateVideo", "SaveVideo", "CLIPTextEncode", "CheckpointLoaderSimple"}


def catalog(info, configured=()):
    checkpoints = choices(info, "CheckpointLoaderSimple", "ckpt_name")
    encoders = choices(info, "LTXAVTextEncoderLoader", "text_encoder")
    gemma = next((v for v in encoders if "gemma" in v.lower() and "12b" in v.lower()), None)
    overrides = {r["checkpoint"]: r["family"] for r in configured}
    result = []
    for checkpoint in checkpoints:
        name = checkpoint.replace("\\", "/").split("/")[-1]
        lower = name.lower()
        family = overrides.get(checkpoint)
        if family is None:
            if re.search(r"ltx[-_ .]?2", lower):
                family = "ltx2"
            elif any(s in lower for s in ("sdxl", "sd_xl", "juggernautxl", "sd-v1", "v1-5-pruned")):
                family = "sd"
        if family not in ("sd", "ltx2") or family == "ltx2" and (not gemma or not LTX_NODES.issubset(info)):
            continue
        ident = hashlib.sha256((family + ":" + checkpoint).encode()).hexdigest()[:24]
        result.append({"id": ident, "name": name, "kind": "video" if family == "ltx2" else "image",
                       "family": family, "checkpoint": checkpoint, "textEncoder": gemma if family == "ltx2" else None,
                       "acceptsImage": family == "ltx2" and {"LoadImage", "LTXVImgToVideoInplace"}.issubset(info)})
    return result


def ltx_graph(values, model, image=None):
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}
    # Single-pass LTX audio/video generation, using ComfyUI's core nodes.
    # Based on Comfy-Org's public LTX 2 examples; no user workflow is imported.
    graph = {
        "1": node("CheckpointLoaderSimple", ckpt_name=model["checkpoint"]),
        "2": node("LTXAVTextEncoderLoader", ckpt_name=model["checkpoint"], text_encoder=model["textEncoder"], device="default"),
        "3": node("CLIPTextEncode", text=values["prompt"], clip=["2", 0]),
        "4": node("CLIPTextEncode", text=values["negative"], clip=["2", 0]),
        "5": node("EmptyLTXVLatentVideo", width=values["width"], height=values["height"], length=values["frames"], batch_size=1),
        "6": node("LTXVAudioVAELoader", ckpt_name=model["checkpoint"]),
        "7": node("LTXVEmptyLatentAudio", frames_number=values["frames"], frame_rate=24, batch_size=1, audio_vae=["6", 0]),
        "8": node("LTXVConcatAVLatent", video_latent=["5", 0], audio_latent=["7", 0]),
        "9": node("LTXVConditioning", positive=["3", 0], negative=["4", 0], frame_rate=24),
        "10": node("CFGGuider", model=["1", 0], positive=["9", 0], negative=["9", 1], cfg=3.0),
        "11": node("RandomNoise", noise_seed=values["seed"]),
        "12": node("KSamplerSelect", sampler_name="euler"),
        "13": node("LTXVScheduler", steps=values["steps"], max_shift=2.05, base_shift=0.95, stretch=True, terminal=0.1, latent=["5", 0]),
        "14": node("SamplerCustomAdvanced", noise=["11", 0], guider=["10", 0], sampler=["12", 0], sigmas=["13", 0], latent_image=["8", 0]),
        "15": node("LTXVSeparateAVLatent", av_latent=["14", 0]),
        "16": node("VAEDecodeTiled", samples=["15", 0], vae=["1", 2], tile_size=512, overlap=64, temporal_size=64, temporal_overlap=8),
        "18": node("CreateVideo", images=["16", 0], fps=24, bit_depth=8),
        "19": node("SaveVideo", video=["18", 0], filename_prefix="ModelDeck/video", format="mp4", codec="h264"),
    }
    if image:
        graph["20"] = node("LoadImage", image=image)
        graph["21"] = node("LTXVImgToVideoInplace", vae=["1", 2], image=["20", 0], latent=["5", 0], strength=1.0, bypass=False)
        graph["8"]["inputs"]["video_latent"] = ["21", 0]
    return graph
