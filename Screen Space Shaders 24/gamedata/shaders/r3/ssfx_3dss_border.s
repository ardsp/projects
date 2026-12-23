function normal(shader, t_base, t_second, t_detail)
	shader	:begin		("ssfx_3dss_mask","ssfx_3dss_border")
			:zb			(false,false)

	shader:dx10texture("s_scopemask", "$user$3dssmask")

	shader:dx10sampler	("smp_nofilter")
end