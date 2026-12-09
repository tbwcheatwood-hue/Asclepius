shader_type spatial;
render_mode cull_disabled, unshaded;

// Earth surface: equirectangular albedo, day/night terminator, rougher land
// than water, and a faint night-side lift so the map never goes fully black.

uniform sampler2D albedo_tex : source_color, filter_linear_mipmap, repeat_enable;
uniform sampler2D ocean_mask : filter_linear_mipmap, repeat_enable, hint_default_black;
uniform vec3 sun_dir = vec3(0.28, 0.34, -0.90);
uniform float night_floor : hint_range(0.0, 0.4) = 0.085;
uniform float terminator_softness : hint_range(0.01, 0.6) = 0.16;
uniform float day_gain : hint_range(0.5, 2.0) = 1.04;
uniform float ocean_cool : hint_range(0.0, 1.0) = 0.55;
uniform float atmosphere_tint : hint_range(0.0, 1.0) = 0.22;
uniform float atmosphere_color_mix : hint_range(0.0, 1.0) = 0.35;

varying vec3 v_world_normal;
varying vec3 v_world_pos;

void vertex() {
	v_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
	v_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
}

void fragment() {
	vec3 base = texture(albedo_tex, UV).rgb;
	float ocean = clamp(texture(ocean_mask, UV).r, 0.0, 1.0);

	// Slight cool cast on water, slight warm lift on land: contrast without
	// painting over the observed colours of the basemap.
	vec3 tinted = mix(base * vec3(1.02, 1.0, 0.97), base * vec3(0.86, 0.96, 1.06), ocean * ocean_cool);

	float ndl = dot(normalize(v_world_normal), normalize(sun_dir));
	float day = smoothstep(-terminator_softness, terminator_softness, ndl);

	vec3 lit = tinted * mix(night_floor, day_gain, day);

	// A thin blue line of scattered light along the limb, brighter on the day side.
	vec3 view_dir = normalize(CAMERA_POSITION_WORLD - v_world_pos);
	float limb = pow(1.0 - clamp(dot(normalize(v_world_normal), view_dir), 0.0, 1.0), 3.0);
	lit += vec3(0.20, 0.42, 0.78) * limb * atmosphere_tint * mix(0.25, 1.0, day);

	ALBEDO = lit;
}
