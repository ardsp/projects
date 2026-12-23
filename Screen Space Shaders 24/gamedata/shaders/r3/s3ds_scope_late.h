#ifndef S3DS_SCOPE_LATE_H
#define S3DS_SCOPE_LATE_H

// Late pass for scope marks (scripted-scopes dev-merge-test c3f99d1, marks part only; 3DSSG Dec 9, user: "do the late
// pass"). A lens with the late lane on (bus_s3ds_lens.w = 1, z_3dss_scope_late.script) draws itself without its marks
// and stashes the marks' share in rt_Position, its second target in the 3DSS reticle pass (phase_3DSSReticle binds
// rt_Generic_0, rt_Position after copying rt_Position to rt_Generic_2, which the lens reads as s_position).
// s3ds_scope_late.ps, drawn by a full screen UI static after post, puts them back over the frame, so TAA, bloom and
// the colour grade never touch them. A stash texel: 1 in .w (a G-buffer texel's packed .w is never exactly 1), the
// scene depth in .z (passes after the reticle pass still read depth there), the 28 bit mark code as fp16 in .xy.
// The lens blends srcalpha / invsrcalpha, so a stash with .w 0 leaves rt_Position as it was.
// The includer declares bus_s3ds_lens and includes s3ds_bus_select.h.

// The level white maps to after post (the late pass skips the scene grade, the marks keep the player's exposure,
// saturation and gamma)
#define LATE_WHITE (249.0 / 255.0)

// Mark codes keep 14 bits per channel over two fp16 ranges each
#define LATE_MARK_X_SPLIT 10240
#define LATE_MARK_Y_SPLIT 14336
#define LATE_MARK_X_CODE 0x1400
#define LATE_MARK_Y_CODE 0x0400
#define LATE_MARK_NEGATIVE 0x8400

// The late marks lane, 0 off, 1 marks
uint late_lane()
{
	return 0;//S3DS_BUS ? uint(bus_s3ds_lens.w) : 0; // SSS24: Temp fix ( Let see how to add compatibility/something for real later )
}

// A colour as the backbuffer gets it after post, with white as the colour that maps to full
float3 late_color(float3 color, float3 white)
{
	float3 c = color / white * pp_img_corrections.x;
	c = lerp(dot(c, LUMINANCE_VECTOR).xxx, c, pp_img_corrections.z);
	return pow(saturate(c), 1.0 / max(pp_img_corrections.y, 0.01)) * LATE_WHITE;
}

// fp16 pattern of a 14 bit mark value, the low values in the positive range and the rest in the negative one
uint late_mark_half(uint v, uint split, uint base)
{
	return v < split ? base + v : LATE_MARK_NEGATIVE + v - split;
}

uint late_mark_value(uint bits, uint split, uint base)
{
	return bits < 0x8000 ? bits - base : bits - LATE_MARK_NEGATIVE + split;
}

// A 28 bit mark code as the .xy pair, its top 14 bits in x
float2 late_mark_code(uint n)
{
	return f16tof32(uint2(late_mark_half(n >> 14, LATE_MARK_X_SPLIT, LATE_MARK_X_CODE), late_mark_half(n & 0x3FFF, LATE_MARK_Y_SPLIT, LATE_MARK_Y_CODE)));
}

uint late_mark_bits(float2 code)
{
	uint2 h = f32tof16(code);
	return (late_mark_value(h.x, LATE_MARK_X_SPLIT, LATE_MARK_X_CODE) << 14) | late_mark_value(h.y, LATE_MARK_Y_SPLIT, LATE_MARK_Y_CODE);
}

// The rt_Position texel of a mark, d is its late colour times coverage and t the share of the scene it lets through, 7 bits each
float4 late_mark_stash(float3 d, float t, float depth)
{
	uint4 q = uint4(round(saturate(float4(d, t)) * 127.0));
	return float4(late_mark_code((q.r << 21) | (q.g << 14) | (q.b << 7) | q.a), depth, 1);
}

// The marks' share of a lens pixel, what the lens adds over t times the scene without them, at the late colour of its
// coverage. The lens tonemapped the marks at the current exposure already, so they take the late colour at unit white
float4 late_mark_share(float3 lens, float3 scene, float alpha, float t, float depth)
{
	float3 mark = (lens - t * scene) / alpha;
	return late_mark_stash(late_color(mark, 1.0.xxx) * alpha, t, depth);
}

// The late static's output for a mark, its colour and one minus its transmittance for the one, invsrcalpha blend
float4 late_mark_color(uint n)
{
	return float4(n >> 21, (n >> 14) & 127, (n >> 7) & 127, 127 - (n & 127)) / 127.0;
}

#endif
