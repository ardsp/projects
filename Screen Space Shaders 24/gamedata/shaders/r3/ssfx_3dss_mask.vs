/**
 * @ Version: SCREEN SPACE SHADERS - UPDATE 24
 * @ Description: 3DSS Scope Mask
 * @ Modified time: 2026-06-11 05:21:55
 * @ Author: https://www.moddb.com/members/ascii1457
 * @ Mod: https://www.moddb.com/mods/stalker-anomaly/addons/screen-space-shaders
 */
 
#include "common.h"
#include "skin.h"

float4 m_center;

struct vf
{
    float4 hpos : SV_Position;
    float2 tc0 : TEXCOORD0;	
};

vf _main (v_model v)
{
    vf o;

    float3 cPos = v.P.xyz - m_center.xyz;
    cPos *= m_center.w;
    v.P.xyz = cPos + m_center.xyz;

    o.hpos = mul(m_WVP, v.P);
    o.tc0 = v.tc.xy;
		
    return o;
}

vf main(v_model_skinned_0 v) { return _main(skinning_0(v)); }