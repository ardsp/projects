#define SSFX_WIND_ISGRASS

#include "common.h"
#include "check_screenspace.h"

#include "screenspace_mvectors.h"

uniform float4 ssfx_floravariation; // Grass Int, Grass Freq, Foliage Int, Foliage Freq

uniform float4 consts; // {1/quant,1/quant,diffusescale,ambient}
uniform float4 wave; // cx,cy,cz,tm
uniform float4 dir2D; 

float4 benders_prevpos[32]; // Prev Frame
float4 benders_pos[32]; // Current Frame
float4 benders_setup;
//float4 exdata[61]; // Terrain Normal [xyz] & Grass alpha [w]
int grass_align;

#ifdef SSFX_WIND
	#include "screenspace_wind.h"
#endif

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

  float4 P_prev = 0;
  
  float H = v.pos.y * length(m1.xyz); // height of vertex (scaled)

#ifndef SSFX_WIND

  // Treewave
  float fractional = v.pos.w;
  
  float dp = calc_cyclic(dot(pos, wave));  
  float inten = H * dp;
  float2 result = calc_xz_wave(dir2D.xz * inten, fractional);
  pos = float4(pos.x + result.x, pos.y, pos.z + result.y, 1.0f);

#else

  float3 P = pos.xyz;
  float3	wind_result = ssfx_wind_grass(pos.xyz, H, ssfx_wind_setup(), false);
	pos = float4(P + wind_result.xyz, 1);

	// Prev Position
	P_prev = float4(P + ssfx_wind_grass(P, H, ssfx_wind_setup(), true), 1);

#endif

	// INTERACTIVE GRASS - SSS Update 15.4
	// https://www.moddb.com/mods/stalker-anomaly/addons/screen-space-shaders/
#ifdef SSFX_INTER_GRASS
#if SSFX_INT_GRASS > 0
	for (int b = 0; b < SSFX_INT_GRASS + 1; b++)
	{
		// Direction, Radius & Bending Strength, Distance and Height Limit
		float3 dir = benders_pos[b + 16].xyz;
		float3 rstr = float3(benders_pos[b].w, benders_pos[b + 16].ww);
		bool non_dynamic = rstr.x <= 0 ? true : false;
		float dist = distance(pos.xz, benders_pos[b].xz);
		float height_limit = 1.0f - saturate(abs(pos.y - benders_pos[b].y) / ( non_dynamic ? 2.0f : rstr.x ));
		height_limit *= H;

		// Adjustments ( Fix Radius or Dynamic Radius )
		rstr.x = non_dynamic ? benders_setup.x : rstr.x;
 		rstr.yz *= non_dynamic ? benders_setup.yz : 1.0f;

		// Strength through distance and bending direction.
		float bend = 1.0f - saturate(dist / (rstr.x + 0.001f));
		float3 bend_dir = normalize(pos.xyz - benders_pos[b].xyz) * bend;
		float3 dir_limit = dir.y >= -1 ? saturate(dot(bend_dir.xyz, dir.xyz) * 5.0f) : 1.0f; // Limit if nedeed

		// Apply direction limit
		bend_dir.xz *= dir_limit.xz;

		// Apply vertex displacement
		pos.xz += bend_dir.xz * 2.0f * rstr.yy * height_limit; 			// Horizontal
		pos.y -= bend * 0.6f * rstr.z * height_limit * dir_limit.y;		// Vertical
	}

	// Prev Frame
	for (int p = 0; p < SSFX_INT_GRASS + 1; p++)
	{
		// Direction, Radius & Bending Strength, Distance and Height Limit
		float3 dir = benders_prevpos[p + 16].xyz;
		float3 rstr = float3(benders_prevpos[p].w, benders_prevpos[p + 16].ww);
		bool non_dynamic = rstr.x <= 0 ? true : false;
		float dist = distance(P_prev.xz, benders_prevpos[p].xz);
		float height_limit = 1.0f - saturate(abs(P_prev.y - benders_prevpos[p].y) / ( non_dynamic ? 2.0f : rstr.x ));
		height_limit *= H;

		// Adjustments ( Fix Radius or Dynamic Radius )
		rstr.x = non_dynamic ? benders_setup.x : rstr.x;
 		rstr.yz *= non_dynamic ? benders_setup.yz : 1.0f;

		// Strength through distance and bending direction.
		float bend = 1.0f - saturate(dist / (rstr.x + 0.001f));
		float3 bend_dir = normalize(P_prev.xyz - benders_prevpos[p].xyz) * bend;
		float3 dir_limit = dir.y >= -1 ? saturate(dot(bend_dir.xyz, dir.xyz) * 5.0f) : 1.0f; // Limit if nedeed

		// Apply direction limit
		bend_dir.xz *= dir_limit.xz;

		P_prev.xz += bend_dir.xz * 2.0f * rstr.yy * height_limit; 			// Horizontal
		P_prev.y -= bend * 0.6f * rstr.z * height_limit * dir_limit.y;		// Vertical
	}
#endif
#endif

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

  float3 N = mul((float3x3)m_WV, det.exdata.xyz);
  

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
	O.vel_prev = mul(m_vp_prev, P_prev);
  
  O.hpos.xy = ssfx_taa_jitter(O.hpos);

#if defined(USE_R2_STATIC_SUN)
  O.tcdh.w = sun; // (,,,dir-occlusion)
#endif
  O.position = float4(Pe, hemi);

  return O;
};
FXVS;
  