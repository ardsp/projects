#include "common.h"

#include "screenspace_mvectors.h"

uniform float4 ssfx_floravariation; // Grass Int, Grass Freq, Foliage Int, Foliage Freq

uniform float4 consts; // {1/quant,1/quant,diffusescale,ambient}

//LVutner: Has to match the CPU struct
struct InstanceData
{
  float3 hpb;
  float scale;
  float3 pos;
  float hemi;
  float4 exdata;
};

//LVutner: Always bound to slot0 (see CPP code)
StructuredBuffer<InstanceData> detail_buffer : register(t0);

float3x3 setMatrix (float3 hpb)
{
  float _ch, _cp, _cb, _sh, _sp, _sb, _cc, _cs, _sc, _ss;

  sincos(hpb.x, _sh, _ch);
  sincos(hpb.y, _sp, _cp);
  sincos(hpb.z, _sb, _cb);

  _cc = _ch*_cb; _cs = _ch*_sb; _sc = _sh*_cb; _ss = _sh*_sb;

  return float3x3(_cc-_sp*_ss, _sp*_sc+_cs, -_cp*_sh,
      -_cp*_sb, 	 _cp*_cb,	  _sp,
      _sp*_cs+_sc, _ss-_sp*_cc, _cp*_ch);
};

v2p_bumped main (v_detail v, uint instance_id : SV_InstanceID)
{
  v2p_bumped O;

  //LVutner: Read our structured buffer
  InstanceData det = detail_buffer[instance_id];

  float3x3 mmhpb = setMatrix(det.hpb);

  float hemi = abs(det.hemi);
  float sun = sign(det.hemi)*0.25f+0.25f;

  float4 m0 = float4(mmhpb[0]*det.scale, det.pos.x);
  float4 m1 = float4(mmhpb[1]*det.scale, det.pos.y);
  float4 m2 = float4(mmhpb[2]*det.scale, det.pos.z);

  // Transform pos to world coords
  float4 pos;
  pos.x = dot(m0, float4(v.pos.xyz, 1.0));
  pos.y = dot(m1, float4(v.pos.xyz, 1.0));
  pos.z = dot(m2, float4(v.pos.xyz, 1.0));
  pos.w = 1.0f;

  float H = v.pos.y * length(m1.xyz); // height of vertex (scaled)

  float3 Pe = mul(m_WV, pos);

  // Normal in world coords
  float3 norm;
  norm.x = pos.x - m0.w;
  norm.y = pos.y - m1.w + .75f; // avoid zero
  norm.z = pos.z - m2.w;

#ifdef USE_DX11
  O.tcdh = float4(v.tc.xy, hemi, sun);
#else
  O.tcdh = float4((v.misc * consts).xyyy);
#endif

  // Final out
  O.hpos = mul(m_WVP, pos);
  float3 orig = mul(m_WV, normalize(norm));

  float3 N = lerp(orig, mul((float3x3)m_WV, v.pos), 0.25);
	float3x3 xform = 0;

	// Normal
	xform[0].z = N.x;
	xform[1].z = N.y;
	xform[2].z = N.z;
	
	// Feed this transform to pixel shader
	O.M1 			= xform[0];
	O.M2 			= xform[1];
	O.M3 			= xform[2];

  // Free - Alpha - Color Hash - Height(?)
  O.sss_extra = float4(0, det.exdata.w, hash12(floor((pos.xz + m0.xx * 2.0f) * ssfx_floravariation.y)), H);


	// Values to calc motion vectors
	O.vel_curr = O.hpos;
	O.vel_prev = mul(m_vp_prev, pos);
  
  O.hpos.xy = ssfx_taa_jitter(O.hpos);

#if defined(USE_R2_STATIC_SUN)
  O.tcdh.w = sun; // (,,,dir-occlusion)
#endif
  O.position = float4(Pe, hemi);

  return O;
}
FXVS;
