shader_type spatial;
render_mode cull_disabled, unshaded, blend_add, depth_draw_never, shadows_disabled;

// One route ribbon. UV.x runs 0..1 along the route, so a travelling pulse is a
// function of that coordinate and time. Colour and alpha come from the route
// kind and the active timeline window.

uniform vec4 route_color : source_color = vec4(0.35, 0.85, 0.65, 1.0);
uniform float alpha : hint_range(0.0, 1.0) = 0.7;
uniform float pulse_speed = 0.16;
uniform float pulse_width : hint_range(0.01, 0.5) = 0.12;
uniform float pulse_strength : hint_range(0.0, 2.0) = 0.9;
uniform float dash_scale = 60.0;
uniform float dashed : hint_range(0.0, 1.0) = 0.0;

varying float v_along;
varying float v_edge;

void vertex() {
	v_along = UV.x;
	v_edge = UV.y;
}

void fragment() {
	// A soft edge across the ribbon width, so the line has no hard border.
	float across = smoothstep(0.0, 0.22, v_edge) * smoothstep(1.0, 0.78, v_edge);

	// A travelling light pulse, and an optional dash pattern for inferred links.
	float head = fract(TIME * pulse_speed);
	float wrapped = abs(fract(v_along - head + 1.0) - 0.5) * 2.0;
	float pulse = 1.0 - smoothstep(0.0, pulse_width, wrapped);
	float gaps = 1.0;
	if (dashed > 0.5) {
		gaps = step(0.35, fract(v_along * dash_scale));
	}

	float strength = (0.55 + pulse * pulse_strength) * across * gaps;
	ALBEDO = route_color.rgb * strength * (1.0 + pulse * 0.8);
	ALPHA = clamp(alpha * strength, 0.0, 1.0);
}
