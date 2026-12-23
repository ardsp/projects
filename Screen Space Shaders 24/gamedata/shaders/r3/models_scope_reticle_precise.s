function normal(shader, t_base, t_second, t_detail)
	shader:begin("models_scope_reticle", "models_scope_reticle_precise")
	: fog(true)
	: zb(true, false)
	: blend(true, blend.srcalpha, blend.invsrcalpha)
	: aref(true, 0)
	: sorting(2, true)
	: distort(true)
	: scopelense(3)
	shader:dx10texture("s_base", t_base)
	
	-- shader:dx10texture("s_prev_frame", "$user$generic_temp")
	shader:dx10texture("s_prev_frame", "$user$scene_final")
	
	shader:dx10texture("s_tonemap", "$user$tonemap")
	
	-- shader:dx10texture("s_heat", "$user$heat")	
	-- shader:dx10texture("s_position", "$user$generic2")
	shader:dx10texture("s_heat", "$user$upscaled_heat")
	shader:dx10texture("s_position", "$user$upscaled_pos")
	
	shader:dx10texture("s_inside", "wpn\\scope_utility\\inside")
	shader:dx10texture("s_dirt", "wpn\\scope_utility\\dirt")
	shader:dx10texture("s_reflection", "wpn\\scope_utility\\reflection")
	shader:dx10texture("s_heat_map", "wpn\\scope_utility\\heat_map")
	-- OWC (user, Dec 5): the thermal palettes (owc_thermal_palettes)
	shader:dx10texture("s_owc_thermal_palettes", "wpn\\scope_utility\\owc_thermal_palettes")
	shader:dx10texture("s_powered_off", "wpn\\eft_echo1\\eft_echo1_screen")
	shader:dx10sampler("smp_base")
	shader:dx10stencil(true, cmp_func.always, 255, 255,
		stencil_op.keep, stencil_op.replace, stencil_op.keep)
	shader:dx10stencil_ref(254)
end
